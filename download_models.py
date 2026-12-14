import os
from huggingface_hub import snapshot_download

HF_TOKEN = os.getenv("HF_TOKEN")
REPO_ID = (
    "Verity3/ml_model"  # e.g., "karthik/dfu-weights"
)
TARGET_DIR = "ml model"  # folder where your models should go

print("Downloading all models from Hugging Face...")
snapshot_download(
    repo_id=REPO_ID,
    local_dir=TARGET_DIR,
    token=HF_TOKEN,
    # ignores git metadata
    ignore_patterns=[".gitattributes", "README.md"],
)
print("All models downloaded successfully!")