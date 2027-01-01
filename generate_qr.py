
import qrcode
import os

# SmartCare QR validation value
qr_data = "SMARTCARE-HOSPITAL-2026"

# Create static folder if it does not exist
os.makedirs("static", exist_ok=True)

# Generate QR code
qr = qrcode.QRCode(
    version=1,
    error_correction=qrcode.constants.ERROR_CORRECT_H,
    box_size=10,
    border=4
)

qr.add_data(qr_data)
qr.make(fit=True)

# Create QR image
image = qr.make_image(
    fill_color="black",
    back_color="white"
)

# Save QR image
image.save("static/smartcare_hospital_qr.png")

print("SmartCare QR Code generated successfully!")
print("Saved at: static/smartcare_hospital_qr.png")
