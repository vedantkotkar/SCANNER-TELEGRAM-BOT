# main.py
import os, io, base64, json, logging
from typing import Optional
from fastapi import FastAPI, File, UploadFile, Header, HTTPException
from pydantic import BaseModel
from PIL import Image
import numpy as np
import cv2
import easyocr
import openai
import uvicorn

# Config via env
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY")
BACKEND_TOKEN = os.environ.get("BACKEND_TOKEN")  # simple auth between bot and backend
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-3.5-turbo")  # or gpt-4o-mini if available

if not OPENAI_API_KEY:
    raise RuntimeError("OPENAI_API_KEY not set in env")

openai.api_key = OPENAI_API_KEY

app = FastAPI()
logger = logging.getLogger("uvicorn.error")

# init EasyOCR reader (English)
reader = easyocr.Reader(['en'], gpu=False)  # set gpu=True if you have GPU

class ExtractResponse(BaseModel):
    first_name: Optional[str] = ""
    middle_name: Optional[str] = ""
    surname: Optional[str] = ""
    class_std: Optional[str] = ""
    mobile: Optional[str] = ""
    school: Optional[str] = ""
    medium: Optional[str] = ""
    raw_ocr: Optional[str] = ""
    raw_llm: Optional[str] = ""

def ocr_image(pil_image: Image.Image) -> str:
    # convert to numpy RGB expected by easyocr
    img_np = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGB2BGR)
    results = reader.readtext(img_np)
    # results: list of (bbox, text, conf)
    texts = [r[1] for r in results if r[1].strip()]
    return "\n".join(texts)

def craft_prompt(ocr_text: str) -> str:
    return f"""
You are an assistant that extracts fields from a fixed school registration form.
Given the raw OCR text (which may contain noise), extract and return a JSON object with keys:
first_name, middle_name, surname, class, mobile, school, medium.
- Use empty string "" for any missing values.
- Mobile should contain only digits (10 digits if possible).
- Return only valid JSON (no extra commentary).
Here is the OCR text (do not hallucinate beyond it):
<<OCR>>
{ocr_text}
<</OCR>>
"""

@app.post("/extract", response_model=ExtractResponse)
async def extract_endpoint(file: UploadFile = File(...), x_backend_token: Optional[str] = Header(None)):
    # simple auth
    if BACKEND_TOKEN and x_backend_token != BACKEND_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")

    contents = await file.read()
    if not contents:
        raise HTTPException(400, "Empty file")

    # basic file size guard
    if len(contents) > 6 * 1024 * 1024:
        raise HTTPException(413, "File too large")

    # open image
    try:
        pil = Image.open(io.BytesIO(contents)).convert("RGB")
    except Exception as e:
        raise HTTPException(400, f"Invalid image: {e}")

    # optional: resize large images to speed things up (1500 px width)
    w, h = pil.size
    if w > 1800:
        new_w = 1500
        new_h = int(h * new_w / w)
        pil = pil.resize((new_w, new_h), Image.LANCZOS)

    # OCR
    try:
        raw_ocr = ocr_image(pil)
    except Exception as e:
        raw_ocr = ""
        logger.exception("OCR failed")

    # LLM cleanup: ask OpenAI to extract JSON
    prompt = craft_prompt(raw_ocr)

    try:
        resp = openai.ChatCompletion.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": "You are a JSON-extracting assistant."},
                {"role": "user", "content": prompt}
            ],
            max_tokens=400,
            temperature=0.0
        )
        llm_text = resp.choices[0].message["content"].strip()
    except Exception as e:
        logger.exception("OpenAI call failed")
        raise HTTPException(502, f"OpenAI error: {e}")

    # Parse JSON inside llm_text
    parsed = {}
    try:
        start = llm_text.find("{")
        end = llm_text.rfind("}")
        if start != -1 and end != -1:
            parsed = json.loads(llm_text[start:end+1])
    except Exception:
        # If parse fails, attempt to return raw LLM text in raw_llm
        parsed = {}

    # build response
    def gv(k):
        return parsed.get(k) if isinstance(parsed, dict) else ""

    out = ExtractResponse(
        first_name = gv("first_name") or gv("firstName") or "",
        middle_name = gv("middle_name") or gv("middleName") or "",
        surname = gv("surname") or gv("last_name") or gv("lastName") or "",
        class_std = gv("class") or gv("class_std") or "",
        mobile = "".join([c for c in (gv("mobile") or "") if c.isdigit()])[:10],
        school = gv("school") or "",
        medium = gv("medium") or "",
        raw_ocr = raw_ocr,
        raw_llm = llm_text
    )

    return out

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
