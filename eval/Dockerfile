# Měřicí prostředí pro eval vytěžování (eval/README.md).
#
# Proč Docker: OCR potřebuje systémový tesseract (+ jazyky a OSD) a poppler;
# v kontejneru jsou vždy stejné verze, takže se měření „před/po" dá opakovat.
# Zdroják uctokitu se do kontejneru jen připojí (-v), nekopíruje se.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-ces tesseract-ocr-eng tesseract-ocr-osd \
        poppler-utils fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        "pdfplumber>=0.11" "openpyxl>=3.1" "pypdfium2>=4" "zxing-cpp>=2.2" \
        "pillow>=10.0" "requests>=2.31" "pdf2image>=1.16" "pytesseract>=0.3.10" \
        "fpdf2>=2.7" "numpy>=1.24" "pytest>=8"

WORKDIR /work
