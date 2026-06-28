import kagglehub

# Download latest version  实际上是CIC-IDS2017
path = kagglehub.dataset_download("prantokumar/ids-dataset-2025")

print("Path to dataset files:", path)