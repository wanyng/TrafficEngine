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
}

int main(int argc, char** argv) {
    assert(argc == 2);
    test_ring();
    test_writer(argv[1]);
    puts("runtime regression passed");
}
