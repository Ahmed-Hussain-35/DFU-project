import os
import io
import cloudinary
import cloudinary.uploader

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)

def upload_image_bytes(raw_bytes: bytes, folder: str = "dfu_originals") -> str:
    """Uploads raw binary bytes directly to Cloudinary (saves RAM)."""
    if not raw_bytes:
        return ""
    try:
        response = cloudinary.uploader.upload(
            io.BytesIO(raw_bytes),
            folder=folder,
            resource_type="image"
        )
        return response.get("secure_url", "")
    except Exception as e:
        print(f"Cloudinary bytes upload error: {e}")
        return ""

def upload_base64_image(base64_str: str, folder: str = "dfu_artifacts") -> str:
    """Uploads a base64 string / data-URI to Cloudinary and returns the secure URL."""
    if not base64_str:
        return ""

    if not base64_str.startswith("data:image"):
        base64_str = f"data:image/png;base64,{base64_str}"

    try:
        response = cloudinary.uploader.upload(base64_str, folder=folder)
        return response.get("secure_url", "")
    except Exception as e:
        print(f"Cloudinary base64 upload error: {e}")
        return ""