import asyncio
import logging
import os
import re
import unicodedata
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI, Form, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from guessit import guessit
from pydantic import BaseModel, Field

from video_metadata import analyze_metadata

FASTSHARE_API = "https://fastshare.cz/api/api_kodi.php"
TRAILER_PLAYER = Path(__file__).with_name("static") / "trailer-player.html"
TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "")
MAX_SIZE_BYTES = 15 * 1024**3
MAX_SEARCH_FILES = 100
MAX_RESULTS = 10
SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
logger = logging.getLogger(__name__)

app = FastAPI(title="Fastshare Async API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SearchRequest(BaseModel):
    title: str = Field(min_length=1)
    tmdb_id: int
    is_movie: bool
    username: str
    password: str
    year: int | None = Field(default=None, ge=1000, le=9999)


def strip_accents(value):
    return "".join(c for c in unicodedata.normalize("NFD", value) if not unicodedata.combining(c))


def title_key(value):
    return " ".join(re.findall(r"[^\W_]+", strip_accents(value).casefold()))


def convert_size_to_bytes(data):
    try:
        unit = (data.get("unit") or "B").strip().upper().replace("IB", "B")
        return int(float(str(data["value"]).replace(",", ".")) * SIZE_UNITS[unit])
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return 0


async def fastshare_json(client, process, **params):
    try:
        response = await client.get(FASTSHARE_API, params={"process": process, **params})
        if process == "login" and response.status_code in (401, 403):
            raise HTTPException(401, "Přihlášení k FastShare selhalo")
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Neplatný formát odpovědi")
        return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "FastShare nevrátil platnou odpověď") from None


async def tmdb_json(client, path, **params):
    response = await client.get(
        f"{TMDB_BASE}/{path}", params={"api_key": TMDB_API_KEY, "language": "cs-CZ", **params}
    )
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Neplatný formát odpovědi TMDB")
    return data


async def stop_tasks(tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def run_phase(phase, items, work, report, concurrency):
    await report(phase, 0, len(items))
    slots = asyncio.Semaphore(concurrency)

    async def limited(item):
        async with slots:
            return await work(item)

    tasks = [asyncio.create_task(limited(item)) for item in items]
    results = []
    try:
        for processed, task in enumerate(asyncio.as_completed(tasks), 1):
            result = await task
            if result is not None:
                results.append(result)
            await report(phase, processed, len(items))
    finally:
        await stop_tasks(tasks)
    return results


async def search(request: SearchRequest, send=None):
    async def report(phase, processed, total, **extra):
        if send:
            await send({
                "type": "progress", "phase": phase, "processed": processed, "total": total, **extra,
            })

    title = request.title.strip()
    if not title:
        raise HTTPException(422, "Zadejte název")
    if not TMDB_API_KEY:
        raise HTTPException(503, "Chybí TMDB_API_KEY")
    requested = guessit(title)
    season, episode = (None, None) if request.is_movie else (requested.get("season"), requested.get("episode"))
    if episode is not None and (not isinstance(season, int) or not isinstance(episode, int)):
        raise HTTPException(422, "Zadejte jednu epizodu ve formátu S01E02")

    kind = "movie" if request.is_movie else "tv"
    date_key = "release_date" if request.is_movie else "first_air_date"
    name_key = "title" if request.is_movie else "name"
    tmdb_path = f"{kind}/{request.tmdb_id}"

    async with httpx.AsyncClient(timeout=15) as client:
        await report("login", 0, 1)
        account = await fastshare_json(client, "login", login=request.username, password=request.password)
        user = account.get("user")
        addon_hash = user.get("hash") if isinstance(user, dict) else None
        if not addon_hash:
            raise HTTPException(401, "Přihlášení k FastShare selhalo")
        await report("login", 1, 1)

        await report("loading", 0, None, found=0)
        details, episode_details = {}, {}
        try:
            details = await tmdb_json(client, tmdb_path)
            if episode is not None and details:
                episode_details = await tmdb_json(client, f"{tmdb_path}/season/{season}/episode/{episode}")
        except (httpx.HTTPError, ValueError):
            logger.warning("Nepodařilo se načíst detail TMDB %s", request.tmdb_id)
        aliases = {
            title_key(name) for name in (details.get(name_key), details.get(f"original_{name_key}")) if name
        }
        requested_year = requested.get("year") if title_key(title) not in aliases else None
        year = request.year or (requested_year if isinstance(requested_year, int) else None)
        catalog_year = (details.get(date_key) or "")[:4]
        episode_year = (episode_details.get("air_date") or "")[:4]
        allowed_years = {catalog_year, episode_year} - {""}
        if year and allowed_years and str(year) not in allowed_years:
            raise HTTPException(422, "Rok neodpovídá zadanému titulu v TMDB")
        if year:
            allowed_years.add(str(year))

        numbered_titles = [name for name in aliases if any(c.isdigit() for c in name)]
        suffix = f" S{season:02d}E{episode:02d}" if episode is not None else ""
        queries = {}
        for name in (details.get(name_key), details.get(f"original_{name_key}"), title):
            if name:
                query = strip_accents(name + suffix if name != title else name)
                queries.setdefault(query.casefold(), query)
        if isinstance(requested_year, int):
            year_match = guessit(title, {"advanced": True})["year"]
            before = title[:year_match.start].rstrip(" ._-([")
            after = title[year_match.end:].lstrip(" ._-)]")
            query = strip_accents(" ".join(part for part in (before, after) if part))
            if query:
                queries.setdefault(query.casefold(), query)
        if request.is_movie and (year or catalog_year):
            name = details.get(name_key) or requested.get("title") or title
            query = strip_accents(f"{name} {year or catalog_year}")
            queries.setdefault(query.casefold(), query)
        files = []
        load_error = None
        loaded = 0
        for processed, query in enumerate(queries.values(), 1):
            remaining = MAX_SEARCH_FILES - len(files)
            if not remaining:
                break
            queries_left = len(queries) - processed + 1
            limit = (remaining + queries_left - 1) // queries_left
            try:
                data = await fastshare_json(client, "search", pagination=limit, term=query, adult="false")
                listing = data.get("search") or {}
                entries = (listing.get("file") or []) if isinstance(listing, dict) else []
                if isinstance(entries, list):
                    files.extend(entries[:limit])
                loaded += 1
            except HTTPException as error:
                load_error = error
            await report("loading", processed, len(queries), found=len(files))
        if not loaded:
            raise load_error

        seen = set()

        async def check_match(file):
            if not isinstance(file, dict):
                return None
            size = convert_size_to_bytes(file.get("data"))
            if not 0 < size <= MAX_SIZE_BYTES:
                return None
            filename, url = file.get("filename"), file.get("download_url")
            if not isinstance(filename, str) or not isinstance(url, str) or not url:
                return None
            try:
                file_id = str(file.get("id") or httpx.URL(url).params.get("id") or "")
                identity = (file_id or url, filename, size)
                if identity in seen:
                    return None
                seen.add(identity)
                normalized = title_key(filename)
                expected = [name for name in numbered_titles if normalized.startswith(name + " ")]
                parsed = guessit(filename, {"expected_title": expected}) if expected else guessit(filename)
                file_year = parsed.get("year")
                if isinstance(file_year, list):
                    file_year = file_year[0]
                if file_year and allowed_years and str(file_year) not in allowed_years:
                    return None
                if episode is not None and (parsed.get("season"), parsed.get("episode")) != (season, episode):
                    return None
                name = parsed.get("title")
                if request.is_movie and parsed.get("season") is not None:
                    return None
                if request.is_movie and isinstance(parsed.get("part"), int):
                    part = guessit(filename, {"advanced": True}).get("part")
                    name = re.sub(r"[._]+", " ", filename[:part.end]).strip(" -")
                if not name:
                    return None
                if title_key(name) not in aliases:
                    params = {"query": name}
                    if catalog_year or year or file_year:
                        year_key = "primary_release_year" if request.is_movie else "first_air_date_year"
                        params[year_key] = catalog_year or year or file_year
                    results = (await tmdb_json(client, f"search/{kind}", **params)).get("results") or []
                    if not results or results[0].get("id") != request.tmdb_id:
                        return None
                return {**file, "id": file_id or None, "size_bytes": size, "parsed": parsed}
            except Exception:
                logger.warning("Přeskočen neověřený soubor %s", file.get("id"))
                return None

        matches = await run_phase("filtering", files, check_match, report, 8)

    # Nejprve ověřit shodu, potom vybrat největší unikátní soubory.
    unique = {}
    for file in sorted(matches, key=lambda file: -file["size_bytes"]):
        unique.setdefault(str(file.get("id") or file["download_url"]), file)
    selected = list(unique.values())[:MAX_RESULTS]
    cookies = httpx.Cookies()
    for domain in ("fastshare.cloud", "fastshare.cz"):
        cookies.set("FASTSHARE", addon_hash, domain=domain)
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, cookies=cookies) as client:
        async def process_file(file):
            try:
                metadata = await analyze_metadata(client, file)
            except Exception:
                logger.warning("Selhala analýza metadat souboru %s", file.get("id"))
                return None
            return {
                "id": file.get("id"), "filename": file["filename"], "download_url": file["download_url"],
                "size_bytes": file["size_bytes"], "metadata": metadata,
            }

        output = await run_phase("metadata", selected, process_file, report, 4)
    output.sort(key=lambda file: (-file["size_bytes"], file["filename"]))
    return {"results": output}


@app.post("/api/process")
async def process(request: Annotated[SearchRequest, Form()]):
    return await search(request)


@app.get("/trailer-player.html", include_in_schema=False)
async def trailer_player():
    """Přehrávač upoutávek z YouTube pro TV aplikaci, která ho vkládá do iframe."""
    return FileResponse(TRAILER_PLAYER)


async def wait_for_cancel(websocket):
    while True:
        message = await websocket.receive_json()
        if isinstance(message, dict) and message.get("type") == "cancel":
            return


@app.websocket("/api/process/ws")
async def process_websocket(websocket: WebSocket):
    """Jedno hledání na spojení. První zpráva obsahuje SearchRequest, další může mít type=cancel."""
    await websocket.accept()
    tasks = []
    try:
        request = SearchRequest.model_validate(await websocket.receive_json())
        job = asyncio.create_task(search(request, websocket.send_json))
        cancel = asyncio.create_task(wait_for_cancel(websocket))
        tasks = [job, cancel]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if cancel in done:
            cancel.result()
            await stop_tasks([job])
            await websocket.send_json({"type": "cancelled"})
        else:
            await websocket.send_json({"type": "result", **job.result()})
    except WebSocketDisconnect:
        return
    except (HTTPException, ValueError) as error:
        await stop_tasks(tasks)
        status, detail = (error.status_code, error.detail) if isinstance(error, HTTPException) else (422, "Neplatná zpráva")
        await websocket.send_json({"type": "error", "status": status, "detail": detail})
    finally:
        await stop_tasks(tasks)
    await websocket.close()
