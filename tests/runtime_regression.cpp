#include "capture.h"
#include "result_writer.h"
#include <algorithm>
#include <cassert>
#include <atomic>
#include <thread>
#include <vector>
#include <cstring>
#include <cerrno>
#include <cstdio>
#include <sys/mman.h>
#include <linux/if_packet.h>

// Inject synthetic kernel blocks into the real capture implementation.
#define private public
#include "../engine/src/capture_afpacket_v3.cpp"
#undef private

static void test_ring() {
    AfpacketV3Capture cap;
    constexpr unsigned block_size = 16384;
    auto* ring = static_cast<unsigned char*>(mmap(nullptr, block_size * 2,
        PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0));
    assert(ring != MAP_FAILED);
    cap.num_sockets_ = 1;
    cap.rings_ = {ring};
    cap.ring_sizes_ = {block_size * 2};
    cap.ring_block_ids_ = {0};
    cap.channels_.resize(1);
    cap.fds_ = {-1};
    cap.req_.tp_block_size = block_size;
    cap.req_.tp_block_nr = 2;
    auto fill = [&](unsigned block, unsigned packets, unsigned first) {
        auto* base = ring + block * block_size;
        auto* bd = reinterpret_cast<tpacket_block_desc*>(base);
        bd->hdr.bh1.block_status = TP_STATUS_USER;
        bd->hdr.bh1.num_pkts = packets;
        bd->hdr.bh1.offset_to_first_pkt = 128;
        for (unsigned i = 0; i < packets; ++i) {
            auto* h = reinterpret_cast<tpacket3_hdr*>(base + 128 + i * 128);
            h->tp_next_offset = i + 1 == packets ? 0 : 128;
            h->tp_mac = 64;
            h->tp_snaplen = 4;
            h->tp_len = 1500;
            h->tp_sec = 100 + i;
            unsigned value = first + i;
            std::memcpy(reinterpret_cast<unsigned char*>(h) + 64, &value, 4);
        }
    };
    auto status = [&](unsigned block) {
        return reinterpret_cast<tpacket_block_desc*>(ring + block * block_size)->hdr.bh1.block_status;
    };
    fill(0, 97, 0);
    fill(1, 3, 97);
    RawPacket batch[32];
    unsigned expected = 0;
    for (int want : {32, 32, 32, 1, 3}) {
        int got = cap.next_batch(0, batch, 32);
        assert(got == want);
        for (int i = 0; i < got; ++i) {
            unsigned value;
            std::memcpy(&value, batch[i].data, 4);
            assert(value == expected++);
            assert(batch[i].wirelen == 1500);
        }
        assert(status(expected <= 97 ? 0 : 1) == TP_STATUS_USER);
    }
    assert(status(0) == TP_STATUS_KERNEL);
    // Kernel can recycle block 0 only after the consumer advanced to block 1.
    fill(0, 1, 100);
    assert(cap.next_batch(0, batch, 32) == 1);
    unsigned value;
    std::memcpy(&value, batch[0].data, 4);
    assert(value == 100);
    assert(status(1) == TP_STATUS_KERNEL);
    assert(status(0) == TP_STATUS_USER);
}

// 上次进程写到一半 (末尾缺换行) 时, 重新打开后先补换行, 新行不会接在残行后面;
// 关闭后文件以完整行结束。
static void test_line_log(const char* directory) {
    std::string path = std::string(directory) + "/torn.jsonl";
    { FILE* f = fopen(path.c_str(), "w"); fputs("{\"a\":1}\n{\"b\":", f); fclose(f); }
    LineLog log;
    assert(log.open(path));
    log.append("{\"c\":3}");
    log.append("{\"d\":4}");
    log.close();
    std::string body;
    { FILE* f = fopen(path.c_str(), "r"); char buf[256]; size_t n = fread(buf, 1, sizeof(buf), f); fclose(f); body.assign(buf, n); }
    assert(body == "{\"a\":1}\n{\"b\":\n{\"c\":3}\n{\"d\":4}\n");
    assert(log.write_errors == 0);
}

static void test_writer(const char* directory) {
    EngineConfig cfg;
    cfg.log_dir = directory;
    cfg.write_features = true;
    cfg.write_results = true;
    cfg.write_explain = true;
    ResultWriter writer;
    std::string error;
    assert(writer.open(cfg, nullptr, error));
    FlowFeatures fv;
    fv.first_ts_ns = 1000000000ULL;
    fv.flowstats.assign(76, 1.0f);
    Decision d;
    d.label_a = "normal";
    d.decision_source_a = "model";
    d.model.has_shap = true;
    d.model.shap_a.assign(76, 0.25f);
    std::atomic<bool> done{false};
    std::thread flush([&] { while (!done.load()) { writer.flush(); std::this_thread::yield(); } });
    std::thread results([&] {
        for (int i = 0; i < 10000; ++i) {
            writer.write_result(fv, d);
            writer.write_features(fv);
        }
    });
    std::thread explain([&] {
        for (int i = 0; i < 10000; ++i) writer.write_explain(fv, d);
    });
    results.join();
    explain.join();
    done = true;
    flush.join();
    writer.close();
    assert(writer.n_results == 10000 && writer.n_explains == 10000);
    // 每个文件恰好 10000 个完整行: 每行以 { 开头、} 结尾
    for (const char* name : {"detection_result.jsonl", "flow_features.jsonl", "explain.jsonl"}) {
        FILE* f = fopen((std::string(directory) + "/" + name).c_str(), "r");
        assert(f);
        int lines = 0, c, prev = '\n', bad = 0;
        while ((c = fgetc(f)) != EOF) {
            if (prev == '\n' && c != '{') bad++;
            if (c == '\n') { lines++; if (prev != '}') bad++; }
            prev = c;
        }
        fclose(f);
        assert(lines == 10000 && bad == 0 && prev == '\n');
    }
}

int main(int argc, char** argv) {
    assert(argc == 2);
    test_ring();
    test_line_log(argv[1]);
    test_writer(argv[1]);
    puts("runtime regression passed");
}
