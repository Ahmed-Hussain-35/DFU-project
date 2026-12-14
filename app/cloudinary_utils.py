import os
import cloudinary
import cloudinary.uploader

# Automatically reads CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET from environment
cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)


def upload_base64_image(base64_str: str, folder: str = "dfu_visits") -> str:
    """Uploads a base64 string to Cloudinary and returns the secure URL."""
    if not base64_str:
        return ""

    # Ensure valid base64 data URI format for Cloudinary
    if not base64_str.startswith("data:image"):
        base64_str = f"data:image/png;base64,{base64_str}"

    try:
        response = cloudinary.uploader.upload(base64_str, folder=folder)
        return response.get("secure_url", "")
    except Exception as e:
        print(f"Cloudinary upload error: {e}")
        return ""