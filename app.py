from flask import Flask, request, render_template, send_file
from PIL import Image, ImageOps
from io import BytesIO
from dotenv import load_dotenv
import requests
import cloudinary
import cloudinary.uploader
import cloudinary.utils
import os

app = Flask(__name__)

# Load environment variables
load_dotenv()

REMOVE_BG_API_KEY = os.getenv("REMOVE_BG_API_KEY")

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
)


@app.route("/")
def index():
    return render_template("index.html")


def process_single_image(input_image_bytes, selected_bg_hex):
    """Remove background, enhance, and return a ready-to-paste passport PIL image."""
    # Step 1: Background removal with custom color
    api_bg_color = selected_bg_hex.lstrip('#')
    
    response = requests.post(
        "https://api.remove.bg/v1.0/removebg",
        files={"image_file": input_image_bytes},
        data={
            "size": "auto",
            "bg_color": api_bg_color
        },
        headers={"X-Api-Key": REMOVE_BG_API_KEY},
    )

    if response.status_code != 200:
        try:
            error_info = response.json()
            if error_info.get("errors"):
                error_code = error_info["errors"][0].get("code", "unknown_error")
                raise ValueError(f"bg_removal_failed:{error_code}:{response.status_code}")
        except ValueError:
            raise
        except Exception:
            pass
        raise ValueError(f"bg_removal_failed:unknown:{response.status_code}")

    bg_removed = BytesIO(response.content)
    img = Image.open(bg_removed)

    if img.mode in ("RGBA", "LA"):
        background = Image.new("RGB", img.size, selected_bg_hex)
        background.paste(img, mask=img.split()[-1])
        processed_img = background
    else:
        processed_img = img.convert("RGB")

    # Step 2: Upload to Cloudinary
    buffer = BytesIO()
    processed_img.save(buffer, format="PNG")
    buffer.seek(0)
    upload_result = cloudinary.uploader.upload(buffer, resource_type="image")
    image_url = upload_result.get("secure_url")
    public_id = upload_result.get("public_id")

    if not image_url:
        raise ValueError("cloudinary_upload_failed")

    # Step 3: Enhance via Cloudinary AI
    enhanced_url = cloudinary.utils.cloudinary_url(
        public_id,
        transformation=[
            {"effect": "gen_restore"},
            {"quality": "auto"},
            {"fetch_format": "auto"},
        ],
    )[0]

    enhanced_img_data = requests.get(enhanced_url).content
    img = Image.open(BytesIO(enhanced_img_data))

    if img.mode in ("RGBA", "LA"):
        background = Image.new("RGB", img.size, selected_bg_hex)
        background.paste(img, mask=img.split()[-1])
        passport_img = background
    else:
        passport_img = img.convert("RGB")

    return passport_img


@app.route("/process", methods=["POST"])
def process():
    print("==== /process endpoint hit ====")

    # Page size definitions: {name: (width_mm, height_mm)}
    PAGE_SIZES = {
        "A4": (210, 297),
        "A5": (148, 210),
        "A6": (105, 148),
        "Letter": (215.9, 279.4),
    }

    # DPI constant for conversion
    DPI = 300
    MM_TO_INCH = 25.4

    # Get page size from form, default to A4
    page_size_name = request.form.get("pageSize", "A4")
    if page_size_name not in PAGE_SIZES:
        page_size_name = "A4"

    # Convert page dimensions from mm to pixels (300 DPI)
    page_width_mm, page_height_mm = PAGE_SIZES[page_size_name]
    page_width = int((page_width_mm * DPI) / MM_TO_INCH)
    page_height = int((page_height_mm * DPI) / MM_TO_INCH)

    # Photo dimensions in mm (kept separate from page dimensions)
    passport_width_mm = float(request.form.get("width", 35))
    passport_height_mm = float(request.form.get("height", 45))
    
    # Convert photo dimensions from mm to pixels (300 DPI)
    passport_width = int((passport_width_mm * DPI) / MM_TO_INCH)
    passport_height = int((passport_height_mm * DPI) / MM_TO_INCH)
    
    # Spacing and border in mm (converted to pixels)
    cutting_gap_mm = float(request.form.get("cuttingGap", 3))
    border_mm = float(request.form.get("border", 0.2))
    
    # Convert spacing and border from mm to pixels (300 DPI) with rounding
    spacing = round((cutting_gap_mm * DPI) / MM_TO_INCH)
    border = round((border_mm * DPI) / MM_TO_INCH)
    
    # NEW: Get background color from form
    selected_bg_color = request.form.get("bgColor", "#ffffff")
    
    margin_x = 10
    margin_y = 10

    # Collect images and their copy counts
    images_data = []

    # Multi-image mode
    i = 0
    while f"image_{i}" in request.files:
        file = request.files[f"image_{i}"]
        copies = int(request.form.get(f"copies_{i}", 6))
        images_data.append((file.read(), copies))
        i += 1

    # Fallback to single image mode
    if not images_data and "image" in request.files:
        file = request.files["image"]
        copies = int(request.form.get("copies", 6))
        images_data.append((file.read(), copies))

    if not images_data:
        return "No image uploaded", 400

    print(f"DEBUG: Processing {len(images_data)} image(s) with page size {page_size_name} ({page_width}x{page_height})")

    # Process all images
    passport_images = []
    for idx, (img_bytes, copies) in enumerate(images_data):
        print(f"DEBUG: Processing image {idx + 1} with {copies} copies")
        try:
            # Pass the bg color to the single image processor
            img = process_single_image(img_bytes, selected_bg_color)
            # Use ImageOps.fit to maintain aspect ratio while fitting to dimensions
            img = ImageOps.fit(img, (passport_width, passport_height), Image.LANCZOS)
            img = ImageOps.expand(img, border=max(1, border), fill="black")
            passport_images.append((img, copies))
        except ValueError as e:
            err_str = str(e)
            if "410" in err_str or "face" in err_str.lower():
                return {"error": "face_detection_failed"}, 410
            elif "429" in err_str or "quota" in err_str.lower():
                return {"error": "quota_exceeded"}, 429
            else:
                print(err_str)
                return {"error": err_str}, 500
                

    paste_w = passport_width + 2 * border
    paste_h = passport_height + 2 * border

    # Build all pages using the selected page dimensions
    pages = []
    current_page = Image.new("RGB", (page_width, page_height), "white")
    x, y = margin_x, margin_y

    def new_page():
        nonlocal current_page, x, y
        pages.append(current_page)
        current_page = Image.new("RGB", (page_width, page_height), "white")
        x, y = margin_x, margin_y

    for passport_img, copies in passport_images:
        for _ in range(copies):
            # Move to next row if needed
            if x + paste_w > page_width - margin_x:
                x = margin_x
                y += paste_h + spacing

            # Move to next page if needed
            if y + paste_h > page_height - margin_y:
                new_page()

            current_page.paste(passport_img, (x, y))
            print(f"DEBUG: Placed at x={x}, y={y}")
            x += paste_w + spacing

    pages.append(current_page)
    print(f"DEBUG: Total pages = {len(pages)}")

    # Export multi-page PDF
    output = BytesIO()
    if len(pages) == 1:
        pages[0].save(output, format="PDF", dpi=(300, 300))
    else:
        pages[0].save(
            output,
            format="PDF",
            dpi=(300, 300),
            save_all=True,
            append_images=pages[1:],
        )
    output.seek(0)
    print("DEBUG: Returning PDF to client")

    return send_file(
        output,
        mimetype="application/pdf",
        as_attachment=True,
        download_name="passport-sheet.pdf",
    )


if __name__ == "__main__":
    # Get the port from the environment variable (Render sets this automatically)
    # If it can't find it (like on your laptop), it defaults to 5000
    import os
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)