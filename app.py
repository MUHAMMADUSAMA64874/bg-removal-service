import io
import logging
import os
import time

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from rembg import new_session, remove

app = FastAPI(title="Background Removal Service", version="1.0.0")
app.mount("/static", StaticFiles(directory="static"), name="static")
logger = logging.getLogger(__name__)

# Load the default model session once
SESSION = new_session("u2net")

MAX_FILE_SIZE = 10 * 1024 * 1024
IMAGE_FORMATS = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
    "image/bmp": "BMP",
    "image/tiff": "TIFF",
}
AUTH_TOKEN = os.getenv("AUTH_TOKEN", "your-secret-token")


@app.post(
    "/remove-bg",
    response_class=Response,
    responses={
        200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}},
        400: {"description": "Empty, invalid or unsupported image"},
        401: {"description": "Invalid token"},
        413: {"description": "File too large"},
    },
)
async def remove_background(
    file: UploadFile = File(...),
    token: str = Form(None),
    authorization: str = Header(None),
    query_token: str = Query(None, alias="token"),
):
    # Preserve the existing query and header precedence for older clients.
    if query_token is not None:
        token = query_token
    elif authorization is not None:
        if authorization.lower().startswith("bearer "):
            token = authorization[7:]
        else:
            token = authorization

    if token != AUTH_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")

    if file.content_type not in IMAGE_FORMATS:
        raise HTTPException(status_code=400, detail="Unsupported file type")

    file_content = await file.read(MAX_FILE_SIZE + 1)
    if not file_content:
        raise HTTPException(status_code=400, detail="Empty file")
    if len(file_content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="File too large")

    # Decode before inference so invalid uploads get a client error. Passing
    # Pillow images through rembg also avoids encoding and decoding PNG twice.
    try:
        image = Image.open(io.BytesIO(file_content), formats=list(IMAGE_FORMATS.values()))
        image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(status_code=400, detail="Invalid image") from exc

    try:
        with image:
            start_time = time.perf_counter()
            output = remove(image, session=SESSION)
            processing_time = time.perf_counter() - start_time
            with output, io.BytesIO() as buffer:
                output.save(buffer, format="PNG")
                return Response(
                    buffer.getvalue(),
                    media_type="image/png",
                    headers={"Processing-Time": f"{processing_time:.2f}s"},
                )
    except Exception as exc:
        logger.exception("Background removal failed")
        raise HTTPException(status_code=500, detail="Processing failed") from exc


@app.get("/")
async def root():
    return RedirectResponse(url="/static/index.html")


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
