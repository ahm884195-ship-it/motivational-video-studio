#!/usr/bin/env python3
"""
Motivational Video Studio — Cloud Backend (FastAPI)
Работает в Google Colab (бесплатно) через Cloudflare Tunnel или локально.
Управляется кнопками с веб-страницы (GitHub Pages).
"""

import asyncio
import os
import re
from collections import Counter
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

import edge_tts
import requests

BASE_DIR = Path(__file__).resolve().parent / "workspace"
SLIDES_DIR = BASE_DIR / "assets" / "slides"
AUDIO_FILE = BASE_DIR / "audio.mp3"
SRT_FILE = BASE_DIR / "subtitles.srt"
MUSIC_FILE = BASE_DIR / "music.mp3"
MIXED_AUDIO = BASE_DIR / "mixed_audio.m4a"
OUTPUT_FILE = BASE_DIR / "output.mp4"

BASE_DIR.mkdir(parents=True, exist_ok=True)
SLIDES_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Motivational Video Studio API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATE = {
    "tts_done": False,
    "tts_duration": 0.0,
    "slides_count": 0,
    "music_uploaded": False,
    "render_status": "idle",  # idle | running | done | error
    "last_message": "Сервер готов к работе",
    "error": "",
    "output_ready": False,
    "output_size_mb": 0.0,
}


def get_audio_duration(path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    out = subprocess.check_output(cmd).decode().strip()
    return float(out)


def list_slides():
    exts = {".jpg", ".jpeg", ".png", ".webp"}
    return sorted(p for p in SLIDES_DIR.iterdir() if p.suffix.lower() in exts)


def create_fallback_slide():
    fallback = SLIDES_DIR / "fallback_dark.png"
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi",
        "-i", "color=c=#111622:s=1920x1080:d=1",
        "-frames:v", "1", str(fallback),
    ], check=True)
    return [fallback]



def _measure_mean_volume(path: Path):
    try:
        r = subprocess.run(
            ["ffmpeg", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, timeout=180,
        )
        for line in (r.stderr or "").splitlines():
            if "mean_volume:" in line:
                return float(line.split("mean_volume:")[1].split("dB")[0].strip())
    except Exception:
        return None
    return None


def _normalize_music_file() -> None:
    tmp = MUSIC_FILE.parent / "music_norm.mp3"
    try:
        subprocess.run([
            "ffmpeg", "-y", "-i", str(MUSIC_FILE),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:a", "libmp3lame", "-b:a", "192k", str(tmp),
        ], check=True, capture_output=True, timeout=300)
        if tmp.exists() and tmp.stat().st_size > 10000:
            tmp.replace(MUSIC_FILE)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _create_local_slide_png(index: int) -> Path:
    import struct, zlib, binascii
    w, h = 1280, 720
    palettes = [
        ((27, 42, 74), (11, 18, 36)),
        ((36, 59, 47), (13, 26, 20)),
        ((58, 35, 64), (24, 14, 30)),
        ((64, 42, 28), (28, 18, 12)),
        ((23, 50, 61), (9, 22, 30)),
        ((45, 31, 51), (18, 12, 24)),
    ]
    top, bottom = palettes[index % len(palettes)]
    SLIDES_DIR.mkdir(parents=True, exist_ok=True)
    out = SLIDES_DIR / f"zz_local_{index:03d}.png"
    raw = bytearray()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        raw += b"\x00" + bytes((r, g, b)) * w
    def chunk(typ, data):
        c = struct.pack(">I", len(data)) + typ + data
        c += struct.pack(">I", binascii.crc32(typ + data) & 0xFFFFFFFF)
        return c
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6))
    png += chunk(b"IEND", b"")
    out.write_bytes(png)
    return out


@app.get("/health")
def health():
    return {"ok": True, "status": "online", "state": STATE}


@app.get("/api/status")
def status():
    STATE["slides_count"] = len(list_slides())
    STATE["music_uploaded"] = MUSIC_FILE.exists()
    STATE["tts_done"] = AUDIO_FILE.exists() and SRT_FILE.exists()
    STATE["output_ready"] = OUTPUT_FILE.exists() and OUTPUT_FILE.stat().st_size > 1000
    if STATE["output_ready"]:
        STATE["output_size_mb"] = round(OUTPUT_FILE.stat().st_size / (1024 * 1024), 2)
    return STATE


class ScriptRequest(BaseModel):
    topic: str = "Discipline Over Motivation — Calm Daily Focus"
    minutes: int = 30
    chapters: int = 6
    provider: str = "gemini"  # gemini | groq
    api_key: Optional[str] = ""


@app.post("/api/script")
def generate_script(req: ScriptRequest):
    try:
        STATE["error"] = ""
        api_key = (req.api_key or "").strip()
        if not api_key:
            raise HTTPException(
                status_code=400,
                detail="Вставьте бесплатный API-ключ (Google AI Studio: https://aistudio.google.com/apikey или Groq: https://console.groq.com/keys)."
            )

        total_words = max(150, int(req.minutes) * 130)
        chapters = max(1, min(12, int(req.chapters)))
        per_ch = max(100, total_words // chapters)

        prompt = (
            f"Write an uplifting, warm, deeply motivating English narration script about: \"{req.topic}\".\n"
            f"Total target length: ~{total_words} words (~{req.minutes} minutes spoken calmly).\n"
            f"Structure it into {chapters} flowing chapters (~{per_ch} words each).\n"
            f"Tone: bright, encouraging, empowering, grounded, NOT depressing.\n"
            f"Use short, clear spoken sentences suitable for voiceover and subtitles. "
            f"Do NOT include markdown headings, bullet lists, stage directions, or notes — plain spoken English paragraphs only."
        )

        STATE["last_message"] = f"Генерация сценария ({req.provider}, ~{total_words} слов)..."

        if req.provider == "gemini":
            # Новый Gemini API endpoint (v1beta/interactions)
            resp = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                json={
                    "model": "gemini-4-hydrogen",
                    "input": prompt,
                },
                timeout=120,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Gemini API error {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            text = None
            if isinstance(data, dict):
                if isinstance(data.get("output"), str):
                    text = data["output"]
                elif isinstance(data.get("outputs"), list) and data["outputs"]:
                    first = data["outputs"][-1]
                    text = first.get("text") if isinstance(first, dict) else str(first)
                elif isinstance(data.get("text"), str):
                    text = data["text"]
                elif isinstance(data.get("candidates"), list) and data["candidates"]:
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
            if not text:
                raise RuntimeError(f"Неожиданный ответ Gemini: {str(data)[:300]}")
            text = text.strip()
        elif req.provider == "groq":
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": "openai/gpt-oss-120b",
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.7,
                },
                timeout=120,
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"].strip()
        else:
            raise HTTPException(status_code=400, detail=f"Неизвестный провайдер: {req.provider}")

        words = len(text.split())
        STATE["last_message"] = f"Сценарий готов: {words} слов"
        return {"ok": True, "text": text, "words": words, "message": STATE["last_message"]}
    except HTTPException:
        raise
    except Exception as e:
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка генерации сценария: {e}"
        raise HTTPException(status_code=500, detail=str(e))


def _call_ai_model(provider: str, api_key: str, prompt: str) -> str:
    """Один вызов модели для всех AI-кнопок сайта (тема/слайды/музыка/YouTube)."""
    if provider == "gemini":
        resp = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            json={"model": "gemini-4-hydrogen", "input": prompt},
            timeout=120,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini API error {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        text = None
        if isinstance(data, dict):
            if isinstance(data.get("output"), str):
                text = data["output"]
            elif isinstance(data.get("outputs"), list) and data["outputs"]:
                first = data["outputs"][-1]
                text = first.get("text") if isinstance(first, dict) else str(first)
            elif isinstance(data.get("text"), str):
                text = data["text"]
            elif isinstance(data.get("candidates"), list) and data["candidates"]:
                text = data["candidates"][0]["content"]["parts"][0]["text"]
        if not text:
            raise RuntimeError(f"Неожиданный ответ Gemini: {str(data)[:300]}")
        return text.strip()
    if provider == "groq":
        resp = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "openai/gpt-oss-120b",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.7,
            },
            timeout=120,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Groq API error {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        return str(data["choices"][0]["message"]["content"]).strip()
    raise RuntimeError(f"Неизвестный провайдер: {provider}")


_SLIDE_STOPWORDS = set(
    "a an the and or but if then else when while of at by for with about against between into through during before after above below to from up down in out on off over under again further once here there all any both each few more most other some such no nor not only own same so than too very can will just should now is am are was were be been being have has had having do does did doing would shall could may might must i you he she it we they me him her us them my your his its our their this that these those what which who whom how why where".split()
)


def _top_words_py(text: str, n: int):
    counts = Counter()
    first = {}
    for idx, w in enumerate(re.findall(r"[a-z][a-z'-]{2,}", (text or "").lower())):
        if w.endswith("'s"):
            w = w[:-2]
        if w in _SLIDE_STOPWORDS or len(w) < 3:
            continue
        if w not in first:
            first[w] = idx
        counts[w] += 1
    return [w for w, _ in sorted(counts.items(), key=lambda kv: (-kv[1], first[kv[0]]))[:n]]


def _fallback_slide_queries(topic: str, script: str, target: int):
    segs = max(1, -(-int(target) // 3))
    topic_words = _top_words_py(topic, 3)[:2]
    words = (script or "").split()
    queries = []
    if words:
        size = max(1, -(-len(words) // segs))
        for i in range(segs):
            chunk = " ".join(words[i * size:(i + 1) * size])
            parts = []
            for w in topic_words + _top_words_py(chunk, 3):
                if w not in parts:
                    parts.append(w)
            q = (" ".join(parts) if parts else "calm motivational") + " cinematic"
            if q not in queries:
                queries.append(q)
    if not queries:
        queries = [(" ".join(topic_words) or "calm motivational") + " cinematic"]
    return queries


def _parse_query_lines(text: str, expected: int):
    out = []
    for raw in (text or "").splitlines():
        q = re.sub(r"^\s*(?:\d+[\).\:-]|[-*•])\s*", "", raw).strip().strip("\"'`")
        if len(q.split()) >= 2 and len(q) <= 140 and q not in out:
            out.append(q)
    return out[:expected] if expected else out


class AiTextRequest(BaseModel):
    provider: str = "groq"  # gemini | groq (берётся из настроек Шага 1)
    api_key: Optional[str] = ""
    task: str = "topic"  # topic | slides | music_query | youtube
    topic: str = ""
    script: str = ""
    minutes: int = 30
    chapters: int = 6
    slides_count: int = 20
    mood: str = ""


@app.post("/api/ai-text")
def generate_ai_text(req: AiTextRequest):
    api_key = (req.api_key or "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="Вставьте API-ключ модели на Шаге 1 (поле провайдера).")
    task = (req.task or "").strip().lower()
    script = (req.script or "").strip()
    topic = (req.topic or "").strip()
    try:
        if task == "topic":
            prompt = (
                "Invent ONE specific, uplifting English YouTube narration video topic. "
                f"Video length about {max(1, int(req.minutes))} minutes, {max(1, int(req.chapters))} chapters. "
                f"Rough seed idea from the user (may be rough or empty): \"{topic}\". "
                "Return ONLY the topic line in English (max 12 words), no quotes, no explanations, no numbering."
            )
            text = _call_ai_model(req.provider, api_key, prompt)
            line = next((ln.strip().strip("\"'`") for ln in text.splitlines() if ln.strip()), text)
            STATE["last_message"] = f"Тема готова: {line}"
            return {"ok": True, "text": line, "lines": [line], "message": STATE["last_message"]}

        if task == "slides":
            target = max(1, min(100, int(req.slides_count)))
            segs = max(1, -(-target // 3))
            prompt = (
                f"Video topic: \"{topic}\". Below is an English narration script. Split it mentally into {segs} sequential visual segments. "
                f"Return EXACTLY {segs} lines, one Pixabay search query per line. Each query: 3-7 English words, a concrete visual scene, "
                "photographic, no text/watermarks/names of people. Format only:\n1. query one\n2. query two\nScript:\n" + script[:9000]
            )
            try:
                text = _call_ai_model(req.provider, api_key, prompt)
                queries = _parse_query_lines(text, segs)
                if len(queries) < max(1, segs // 2):
                    queries = _fallback_slide_queries(topic, script, target)
                    msg = f"Темы слайдов готовы (запасной автоподбор по сценарию): {len(queries)} шт."
                else:
                    msg = f"Темы слайдов от модели готовы: {len(queries)} шт."
            except Exception as e:
                queries = _fallback_slide_queries(topic, script, target)
                msg = f"Модель недоступна ({e}), применён запасной автоподбор по сценарию: {len(queries)} шт."
            STATE["last_message"] = msg
            return {"ok": True, "text": "\n".join(queries), "lines": queries, "message": msg}

        if task == "music_query":
            mood_labels = {
                "ambient_piano": "uplifting ambient piano",
                "deep_focus": "deep focus discipline ambient",
                "warm_pad": "warm inspiring pad",
            }
            mood_txt = mood_labels.get(req.mood, (req.mood or "motivational").replace("_", " "))
            prompt = (
                f"Video topic: \"{topic}\". Music mood: {mood_txt}. "
                "Return ONLY one English music search query (5-8 words) for finding an instrumental background track: "
                "use words like calm, motivational, piano, ambient, instrumental, no vocals. No quotes, no explanations."
            )
            text = _call_ai_model(req.provider, api_key, prompt)
            line = next((ln.strip().strip("\"'`") for ln in text.splitlines() if ln.strip()), text)
            STATE["last_message"] = f"Запрос музыки готов: {line}"
            return {"ok": True, "text": line, "lines": [line], "message": STATE["last_message"]}

        if task == "youtube":
            prompt = (
                f"Video topic: \"{topic}\". Based on this English narration script, write publishable YouTube metadata:\n"
                "1) ONE catchy title line (max 70 characters, no clickbait caps),\n"
                "2) blank line,\n3) description 2-3 warm sentences,\n4) one line of hashtags.\n"
                "Return only that text, no markdown headings.\nScript:\n" + script[:6000]
            )
            text = _call_ai_model(req.provider, api_key, prompt)
            STATE["last_message"] = "Название и описание для YouTube готовы."
            return {"ok": True, "text": text, "lines": [text], "message": STATE["last_message"]}

        raise HTTPException(status_code=400, detail=f"Неизвестная задача генерации текста: {task}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Модель ({req.provider}) ошибка: {e}")


class TTSRequest(BaseModel):
    text: str
    voice: str = "en-US-AndrewNeural"
    rate: str = "-5%"


@app.post("/api/tts")
async def generate_tts(req: TTSRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Текст сценария пуст.")

    try:
        STATE["last_message"] = f"Генерация озвучки ({req.voice})..."
        STATE["error"] = ""
        communicate = edge_tts.Communicate(text=text, voice=req.voice, rate=req.rate)
        submaker = edge_tts.SubMaker()

        with open(AUDIO_FILE, "wb") as f:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    f.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    submaker.feed(chunk)

        SRT_FILE.write_text(submaker.get_srt(), encoding="utf-8")
        duration = get_audio_duration(AUDIO_FILE)
        STATE["tts_done"] = True
        STATE["tts_duration"] = round(duration, 1)
        STATE["last_message"] = f"Озвучка готова: {duration:.1f} сек ({SRT_FILE.name} создан)"
        return {"ok": True, "duration": STATE["tts_duration"], "message": STATE["last_message"]}
    except Exception as e:
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка озвучки: {e}"
        raise HTTPException(status_code=500, detail=str(e))


class SlidesRequest(BaseModel):
    keywords: str = "dark aesthetic mountains, morning fog, city night"
    count: int = 20
    pixabay_api_key: Optional[str] = ""


@app.post("/api/slides")
def prepare_slides(req: SlidesRequest):
    try:
        STATE["error"] = ""
        SLIDES_DIR.mkdir(parents=True, exist_ok=True)
        api_key = (req.pixabay_api_key or os.environ.get("PIXABAY_API_KEY", "")).strip()
        queries = [q.strip() for q in req.keywords.split(",") if q.strip()] or ["mountains dark"]
        target = max(1, min(100, int(req.count)))
        per_query = max(3, (target + len(queries) - 1) // len(queries))
        saved = []
        errors = []
        tmp_dir = SLIDES_DIR.parent / "slides_incoming"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        for old in tmp_dir.iterdir():
            old.unlink(missing_ok=True)
        if api_key:
            for q in queries:
                if len(saved) >= target:
                    break
                try:
                    resp = requests.get(
                        "https://pixabay.com/api/",
                        params={
                            "key": api_key,
                            "q": q,
                            "image_type": "photo",
                            "orientation": "horizontal",
                            "min_width": 1280,
                            "per_page": min(50, max(3, per_query)),
                            "safesearch": "true",
                        },
                        timeout=30,
                    )
                    resp.raise_for_status()
                    hits = resp.json().get("hits", []) or []
                except Exception as e:
                    errors.append(f"{q[:24]}: {e}")
                    continue
                for hit in hits:
                    if len(saved) >= target:
                        break
                    url = hit.get("largeImageURL") or hit.get("webformatURL")
                    if not url:
                        continue
                    try:
                        data = requests.get(url, timeout=30).content
                        if len(data) < 5000 or not (data[:2] == b"\xff\xd8" or data[:4] == b"\x89PNG"):
                            continue
                        out = tmp_dir / f"pixabay_{hit.get('id', len(saved))}.jpg"
                        out.write_bytes(data)
                        saved.append(out)
                        STATE["progress"] = int((len(saved) / target) * 100)
                        STATE["progress_label"] = f"Слайды: {len(saved)}/{target}"
                    except Exception as e:
                        errors.append(f"{q[:24]}: {e}")
                        continue
        else:
            errors.append("ключ Pixabay не указан")
        for old in list_slides():
            old.unlink(missing_ok=True)
        final = []
        for p in saved:
            dest = SLIDES_DIR / p.name
            p.replace(dest)
            final.append(dest)
        local_added = 0
        idx = len(final)
        while len(final) < target:
            try:
                final.append(_create_local_slide_png(idx))
                local_added += 1
            except Exception as e:
                errors.append(f"локальный слайд: {e}")
                break
            idx += 1
        if not final:
            final = create_fallback_slide()
        STATE["slides_count"] = len(final)
        err_note = ("; ошибки: " + "; ".join(errors[:3])) if errors else ""
        STATE["last_message"] = f"Слайдов готово: {len(final)} из {target} (фото {len(saved)}, локальных {local_added}){err_note}"
        return {"ok": True, "count": len(final), "mode": "pixabay" if saved else "local", "message": STATE["last_message"]}
    except Exception as e:
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка слайдов: {e}"
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/slides/upload")
async def upload_slides(files: list[UploadFile] = File(...)):
    try:
        STATE["error"] = ""
        for old in list_slides():
            old.unlink(missing_ok=True)
        saved = 0
        for f in files:
            data = await f.read()
            if not data:
                continue
            ext = Path(f.filename or "slide.jpg").suffix.lower() or ".jpg"
            out = SLIDES_DIR / f"custom_{saved + 1:03d}{ext}"
            out.write_bytes(data)
            saved += 1
        if saved == 0:
            raise HTTPException(status_code=400, detail="Не загружено ни одного файла.")
        STATE["slides_count"] = saved
        STATE["last_message"] = f"Загружено своих фото: {saved} шт."
        return {"ok": True, "count": saved, "mode": "upload", "message": STATE["last_message"]}
    except HTTPException:
        raise
    except Exception as e:
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка загрузки фото: {e}"
        raise HTTPException(status_code=500, detail=str(e))


class MusicGenRequest(BaseModel):
    engine: str = "ambient_pad"  # ambient_pad | piano_arpeggio
    mood: str = "ambient_piano"  # ambient_piano | deep_focus | warm_pad
    duration_sec: int = 60


class MusicSearchRequest(BaseModel):
    source: str = "jamendo"  # jamendo | freesound
    query: str = "ambient piano motivational"
    api_key: Optional[str] = ""


def _synthesize_ambient_wav(out_path: Path, mood: str, duration_sec: int, engine: str = "ambient_pad"):
    import math, struct, wave
    sr = 44100
    dur = max(15, min(300, int(duration_sec)))
    n_samples = sr * dur

    chords = {
        "ambient_piano": [
            [110.0, 164.81, 220.0, 261.63, 329.63],
            [87.31, 130.81, 174.61, 220.0, 261.63],
            [130.81, 196.0, 261.63, 329.63, 392.0],
            [98.0, 146.83, 196.0, 246.94, 293.66],
        ],
        "deep_focus": [
            [82.41, 123.47, 164.81, 196.0],
            [65.41, 98.0, 130.81, 164.81],
            [73.42, 110.0, 146.83, 185.0],
            [98.0, 146.83, 196.0, 246.94],
        ],
        "warm_pad": [
            [130.81, 164.81, 196.0, 246.94],
            [110.0, 130.81, 164.81, 196.0],
            [87.31, 130.81, 164.81, 220.0],
            [98.0, 146.83, 196.0, 293.66],
        ],
    }
    prog = chords.get(mood, chords["ambient_piano"])
    chord_len = 8.0

    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)

        buf = bytearray()
        two_pi = 2.0 * math.pi
        for i in range(n_samples):
            t = i / sr
            ci = int(t / chord_len) % len(prog)
            local_t = t % chord_len
            env = math.sin(math.pi * (local_t / chord_len)) ** 0.7
            lfo = 0.85 + 0.15 * math.sin(two_pi * 0.12 * t)
            freqs = prog[ci]
            s_l = 0.0
            s_r = 0.0

            if engine == "piano_arpeggio":
                step = int(local_t / 1.0)
                note_t = local_t % 1.0
                note_f = freqs[step % len(freqs)] * (2.0 if step % 2 == 1 else 1.0)
                pluck = math.exp(-3.2 * note_t) * (1.0 - math.exp(-80.0 * note_t))
                s_l += math.sin(two_pi * note_f * t) * pluck * 0.65
                s_r += math.sin(two_pi * note_f * 1.001 * t) * pluck * 0.65
                for idx, f in enumerate(freqs[:3]):
                    pad = math.sin(two_pi * f * t) * 0.18
                    s_l += pad
                    s_r += pad
            else:
                for idx, f in enumerate(freqs):
                    w_l = math.sin(two_pi * (f * 0.999) * t + idx * 0.5)
                    w_r = math.sin(two_pi * (f * 1.001) * t + idx * 0.7)
                    w_l += 0.25 * math.sin(two_pi * (f * 2.0) * t)
                    w_r += 0.25 * math.sin(two_pi * (f * 2.0) * t)
                    weight = 1.0 / (idx + 1.2)
                    s_l += w_l * weight
                    s_r += w_r * weight

            edge = 1.0
            if t < 2.0:
                edge = t / 2.0
            elif t > dur - 3.0:
                edge = max(0.0, (dur - t) / 3.0)

            gain = (0.32 if engine == "piano_arpeggio" else 0.28) * env * lfo * edge
            val_l = max(-32767, min(32767, int(s_l * gain * 32767)))
            val_r = max(-32767, min(32767, int(s_r * gain * 32767)))
            buf += struct.pack("<hh", val_l, val_r)
            if len(buf) >= 65536:
                wf.writeframes(buf)
                buf.clear()
        if buf:
            wf.writeframes(buf)


@app.post("/api/music/generate")
def generate_music(req: MusicGenRequest):
    try:
        STATE["error"] = ""
        wav_tmp = BASE_DIR / "music_tmp.wav"
        _synthesize_ambient_wav(wav_tmp, req.mood, req.duration_sec, req.engine)
        subprocess.run([
            "ffmpeg", "-y", "-i", str(wav_tmp),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:a", "libmp3lame", "-b:a", "192k",
            str(MUSIC_FILE),
        ], check=True)
        wav_tmp.unlink(missing_ok=True)
        STATE["music_uploaded"] = True
        mb = MUSIC_FILE.stat().st_size / (1024 * 1024)
        mv = _measure_mean_volume(MUSIC_FILE)
        mv_note = f", средняя громкость {mv:.1f} dB" if mv is not None else ""
        STATE["last_message"] = f"Музыка сгенерирована ({req.engine} / {req.mood}, {req.duration_sec} сек, {mb:.2f} MB{mv_note})"
        return {"ok": True, "message": STATE["last_message"]}
    except Exception as e:
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка генерации музыки: {e}"
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/music/search")
def search_music(req: MusicSearchRequest):
    try:
        STATE["error"] = ""
        api_key = (req.api_key or "").strip()
        if not api_key:
            raise HTTPException(status_code=400, detail=f"Укажите бесплатный API-ключ для {req.source}.")

        if req.source == "jamendo":
            resp = requests.get(
                "https://api.jamendo.com/v3.0/tracks/",
                params={
                    "client_id": api_key,
                    "format": "json",
                    "limit": 5,
                    "search": req.query,
                    "vocalinstrumental": "instrumental",
                    "audioformat": "mp32",
                },
                timeout=30,
            )
            resp.raise_for_status()
            tracks = resp.json().get("results", [])
            if not tracks:
                raise RuntimeError("На Jamendo ничего не найдено по этому запросу.")
            pick = tracks[0]
            audio_url = pick.get("audio") or pick.get("audiodownload")
            title = f"{pick.get('artist_name', '')} — {pick.get('name', 'track')}"
        elif req.source == "freesound":
            resp = requests.get(
                "https://freesound.org/apiv2/search/text/",
                params={
                    "query": req.query,
                    "token": api_key,
                    "fields": "id,name,previews,duration",
                    "filter": "duration:[30 TO 600]",
                    "page_size": 5,
                },
                timeout=30,
            )
            resp.raise_for_status()
            tracks = resp.json().get("results", [])
            if not tracks:
                raise RuntimeError("На Freesound ничего не найдено по этому запросу.")
            pick = tracks[0]
            previews = pick.get("previews", {})
            audio_url = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3")
            title = pick.get("name", "freesound_track")
        else:
            raise HTTPException(status_code=400, detail=f"Неизвестный источник: {req.source}")

        if not audio_url:
            raise RuntimeError("Не удалось получить ссылку на аудиофайл.")

        data = requests.get(audio_url, timeout=60).content
        MUSIC_FILE.write_bytes(data)
        _normalize_music_file()
        STATE["music_uploaded"] = True
        mb = len(data) / (1024 * 1024)
        STATE["last_message"] = f"Скачан трек ({req.source}): {title} ({mb:.2f} MB)"
        return {"ok": True, "title": title, "message": STATE["last_message"]}
    except HTTPException:
        raise
    except Exception as e:
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка поиска музыки: {e}"
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/music")
async def upload_music(file: UploadFile = File(...)):
    try:
        data = await file.read()
        MUSIC_FILE.write_bytes(data)
        STATE["music_uploaded"] = True
        mb = len(data) / (1024 * 1024)
        STATE["last_message"] = f"Музыка загружена: {file.filename} ({mb:.1f} MB)"
        return {"ok": True, "message": STATE["last_message"]}
    except Exception as e:
        STATE["error"] = str(e)
        raise HTTPException(status_code=500, detail=str(e))


class RenderRequest(BaseModel):
    res: str = "1920x1080"
    bg_dim: float = 45.0
    music_volume: float = 15.0
    test_mode: bool = True


def _render_worker(req: RenderRequest):
    try:
        STATE["render_status"] = "running"
        STATE["output_ready"] = False
        STATE["error"] = ""
        STATE["last_message"] = "Шаг 1/2: Сведение аудио..."

        if not AUDIO_FILE.exists():
            raise RuntimeError("Сначала сгенерируйте озвучку (Шаг 2).")

        duration = get_audio_duration(AUDIO_FILE)
        if req.test_mode:
            duration = min(duration, 60.0)

        # Сведение аудио
        if MUSIC_FILE.exists():
            mv = _measure_mean_volume(MUSIC_FILE)
            if mv is None or mv < -42.0:
                raise RuntimeError(f"Музыка слишком тихая (средняя громкость {mv} dB) — перегенерируйте шаг 4.")
            vol = max(0.01, min(1.0, float(req.music_volume) / 100.0))
            cmd_audio = [
                "ffmpeg", "-y",
                "-i", str(AUDIO_FILE),
                "-stream_loop", "-1", "-i", str(MUSIC_FILE),
                "-filter_complex",
                f"[1:a]volume={vol:.2f}[m];[0:a][m]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]",
                "-map", "[aout]",
                "-t", f"{duration:.2f}",
                "-c:a", "aac", "-b:a", "192k", str(MIXED_AUDIO),
            ]
        else:
            cmd_audio = [
                "ffmpeg", "-y", "-i", str(AUDIO_FILE),
                "-t", f"{duration:.2f}",
                "-c:a", "aac", "-b:a", "192k", str(MIXED_AUDIO),
            ]
        subprocess.run(cmd_audio, check=True)

        # Слайды
        slides = list_slides()
        if not slides:
            slides = create_fallback_slide()
        if req.test_mode:
            slides = slides[:3]

        w, h = map(int, req.res.lower().split("x"))
        dim_alpha = max(0.0, min(0.9, float(req.bg_dim) / 100.0))
        STATE["last_message"] = f"Шаг 2/2: Рендер видео ({req.res}, {duration:.0f} сек)..."

        # Нормализуем слайды к одному размеру и формату (защита от exit 183 в concat demuxer)
        norm_dir = BASE_DIR / "norm_slides"
        norm_dir.mkdir(parents=True, exist_ok=True)
        for old in norm_dir.iterdir():
            old.unlink(missing_ok=True)

        norm_slides = []
        for idx, s in enumerate(slides):
            out_s = norm_dir / f"slide_{idx:03d}.jpg"
            r_norm = subprocess.run([
                "ffmpeg", "-y", "-i", str(s),
                "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},drawbox=color=black@{dim_alpha:.2f}:t=fill",
                "-frames:v", "1", "-q:v", "2", str(out_s),
            ], capture_output=True, text=True)
            if r_norm.returncode == 0 and out_s.exists():
                norm_slides.append(out_s)

        if not norm_slides:
            fallback = create_fallback_slide()[0]
            out_s = norm_dir / "slide_000.jpg"
            subprocess.run([
                "ffmpeg", "-y", "-i", str(fallback),
                "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},drawbox=color=black@{dim_alpha:.2f}:t=fill",
                "-frames:v", "1", str(out_s),
            ], check=True)
            norm_slides = [out_s]

        sec_per_slide = max(4.0, duration / len(norm_slides))
        concat_file = BASE_DIR / "slides_concat.txt"
        lines = []
        for s in norm_slides:
            p = str(s).replace("\\", "/").replace("'", "'\\''")
            lines.append(f"file '{p}'")
            lines.append(f"duration {sec_per_slide:.2f}")
        last_p = str(norm_slides[-1]).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{last_p}'")
        concat_file.write_text("\n".join(lines), encoding="utf-8")

        cmd_video = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_file),
            "-i", str(MIXED_AUDIO),
        ]
        # Добавляем субтитры только если файл непустой
        if SRT_FILE.exists() and SRT_FILE.stat().st_size > 20:
            vf = (
                f"subtitles={SRT_FILE.name}:"
                "force_style='FontSize=22,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,Alignment=2,MarginV=48'"
            )
            cmd_video += ["-vf", vf]

        cmd_video += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            "-shortest",
            "-progress", "pipe:1",
            "-nostats",
            str(OUTPUT_FILE),
        ]
        STATE["progress"] = 30
        STATE["progress_label"] = "Рендер видео (FFmpeg)..."
        proc = subprocess.Popen(cmd_video, cwd=BASE_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        dur_us = max(1.0, duration * 1_000_000.0)
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_us="):
                try:
                    us = float(line.split("=", 1)[1])
                    pct = 30 + int(min(1.0, max(0.0, us / dur_us)) * 69)
                    STATE["progress"] = pct
                    STATE["progress_label"] = f"Рендер видео: {pct}%"
                except Exception:
                    pass
        stderr_out = proc.stderr.read()
        proc.wait()
        if proc.returncode != 0:
            tail = "\n".join((stderr_out or "").splitlines()[-10:])
            raise RuntimeError(f"FFmpeg error ({proc.returncode}): {tail}")

        STATE["render_status"] = "done"
        STATE["progress"] = 100
        STATE["progress_label"] = "Готово (100%)"
        STATE["output_ready"] = True
        STATE["output_size_mb"] = round(OUTPUT_FILE.stat().st_size / (1024 * 1024), 2)
        STATE["last_message"] = f"ГОТОВО! output.mp4 собран ({STATE['output_size_mb']} MB)"
    except Exception as e:
        STATE["render_status"] = "error"
        STATE["error"] = str(e)
        STATE["last_message"] = f"Ошибка рендера: {e}"


@app.post("/api/render")
def start_render(req: RenderRequest):
    if STATE["render_status"] == "running":
        return {"ok": False, "message": "Рендер уже идёт, подождите."}
    t = threading.Thread(target=_render_worker, args=(req,), daemon=True)
    t.start()
    return {"ok": True, "message": "Рендер запущен в фоне."}


@app.get("/api/download")
def download_output():
    if not OUTPUT_FILE.exists():
        raise HTTPException(status_code=404, detail="output.mp4 ещё не создан.")
    return FileResponse(path=str(OUTPUT_FILE), filename="output.mp4", media_type="video/mp4")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
