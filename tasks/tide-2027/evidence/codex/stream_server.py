"""年越し画面試験用: frontend/ の静的配信 + 実物の潮位 router（時計だけ固定）。127.0.0.1 のみ。
使い方: serve.py <port> <JSONL directory> <ISO 時刻 | real>"""
import sys
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "backend")); sys.dont_write_bytecode = True
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from app.api import live_tide, tide
from app.services import tide_service
port, data, now = int(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
tide_service._RUNTIME_BASE = data
if now != "real":
    NOW = datetime.fromisoformat(now)
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None): return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)
    for m in (tide, live_tide, tide_service): m.datetime = Fixed
app = FastAPI(); app.include_router(tide.router); app.include_router(live_tide.router)
@app.api_route("/{path:path}", methods=["GET", "HEAD"])
def static(path: str, request: Request):
    base = (ROOT / "frontend").resolve()
    for c in (base / (path or "index.html"), base / f"{path}.html"):  # nginx の try_files 相当
        if c.resolve().is_relative_to(base) and c.is_file():
            rng = request.headers.get("range", "")
            if rng.startswith("bytes=") and rng[6:].split("-")[-1]:  # PMTiles は範囲要求が前提
                a, b = (int(x) for x in rng[6:].split("-")); size = c.stat().st_size; b = min(b, size - 1)
                with c.open("rb") as f: f.seek(a); body = f.read(b - a + 1)
                return Response(body, 206, {"Content-Range": f"bytes {a}-{b}/{size}", "Accept-Ranges": "bytes"})
            return FileResponse(c)
    if path.startswith("api/"): return JSONResponse({"count": 0, "items": [], "areas": [], "stations": []})  # 潮位以外の API は空
    return JSONResponse({}, 404)
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
