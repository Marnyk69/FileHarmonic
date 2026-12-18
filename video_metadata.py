import asyncio
import logging
import re

from babelfish import Language
from pymediainfo import MediaInfo

SAMPLE_SIZES = (128 * 1024, 512 * 1024, 3 * 1024**2)
logger = logging.getLogger(__name__)


class VideoSample:
    """Zpřístupní stažené úseky na původních offsetech souboru."""

    def __init__(self, head, size, tail=b"", tail_start=0):
        self.head, self.size = head, size
        self.tail, self.tail_start = tail, tail_start
        self.offset = 0

    def seek(self, offset, whence=0):
        self.offset = self.size + offset if whence == 2 else offset
        return self.offset

    def tell(self):
        return self.offset

    def read(self, length):
        if self.offset < len(self.head):
            chunk = self.head[self.offset:self.offset + length]
        elif self.tail and self.offset >= self.tail_start:
            offset = self.offset - self.tail_start
            chunk = self.tail[offset:offset + length]
        else:
            return b""
        self.offset += len(chunk)
        return chunk


async def read_range(client, url, start, end):
    headers = {"Range": f"bytes={start}-{end - 1}", "Accept-Encoding": "identity"}
    async with client.stream("GET", url, headers=headers) as response:
        response.raise_for_status()
        total = None
        ranged = response.status_code == 206
        if ranged:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if not match:
                raise ValueError("Chybí platný Content-Range")
            first, last, total = map(int, match.groups())
            if first != start or not first <= last < min(end, total):
                raise ValueError("Server vrátil jiný rozsah")
        elif start:
            return b"", None, False
        elif response.headers.get("Content-Length", "").isdigit():
            total = int(response.headers["Content-Length"])
        sample = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=32 * 1024):
            sample.extend(chunk[:end - start - len(sample)])
            if len(sample) >= end - start:
                break
        if ranged and len(sample) != last - first + 1:
            raise ValueError("Server vrátil neúplný rozsah")
        return bytes(sample), total, ranged


def video_modes(value):
    dolby_vision = bool(re.search(r"\b(?:dolby[ ._-]*vision|dovi|dv|dvhe|dvh1|dva1|dvav)\b", value, re.I))
    match = re.search(r"\b(?:HDR10|HDR|HLG|PQ)\b\+?|SMPTE ST 208[46]", value, re.I)
    hdr_format = value.strip() if dolby_vision or match else None
    return {"hdr": bool(hdr_format), "hdr_format": hdr_format, "dolby_vision": dolby_vision}


def int_field(value):
    match = re.match(r"\d+", str(value))
    return int(match[0]) if match else None


def subtitle_language(value):
    if not value:
        return None
    if isinstance(value, Language):
        language = getattr(value, "alpha2", value.alpha3)
        return "-".join(str(part) for part in (language, value.script, value.country) if part)

    code, *subtags = value.strip().lower().replace("_", "-").split("-")
    for convert in (Language.fromietf, Language.fromalpha3b, Language.fromname):
        try:
            language = str(convert(code))
            break
        except (ValueError, AttributeError):
            continue
    else:
        return "und"
    if subtags and len(subtags[0]) == 4 and subtags[0].isalpha():
        subtags[0] = subtags[0].title()
        region_index = 1
    else:
        region_index = 0
    if len(subtags) > region_index and len(subtags[region_index]) == 2:
        subtags[region_index] = subtags[region_index].upper()
    return "-".join((language, *subtags))


def extract_metadata(sample):
    media = MediaInfo.parse(sample)
    video, audio, text = [], [], []
    for track in media.video_tracks:
        modes = " / ".join(dict.fromkeys(filter(None, (
            track.hdr_format, track.hdr_format_compatibility, track.transfer_characteristics,
        ))))
        video.append({
            "codec": track.codec_id, "width": int_field(track.width), "height": int_field(track.height),
            "format": track.format, "bit_rate": track.bit_rate, **video_modes(modes),
        })
    for track in media.audio_tracks:
        channels = int_field(track.channel_s)
        layout = track.channel_layout
        profile = track.commercial_name_if_any or track.commercial_name or track.format_profile
        atmos = " ".join(filter(None, (profile, track.format_profile, track.format_additionalfeatures)))
        audio.append({
            "codec": track.format, "language": track.language, "channels": channels,
            "sampling_rate": track.sampling_rate, "channel_layout": layout,
            "profile": profile, "surround": (channels or 0) - (layout or "").split().count("LFE") > 3,
            "dolby_atmos": bool(re.search(r"\b(atmos|joc)\b", atmos, re.I)),
        })
    for track in media.text_tracks:
        text.append({"language": subtitle_language(track.language), "title": track.title, "format": track.format})
    return {"source": "mediainfo", "video": video, "audio": audio, "text": text}


def values(value):
    return value if isinstance(value, list) else [value] if value is not None else []


def filename_metadata(filename, parsed):
    size = int_field(parsed.get("screen_size"))
    width = {480: 854, 576: 1024, 720: 1280, 1080: 1920, 1440: 2560, 2160: 3840, 4320: 7680}.get(size)
    hdr_label = re.search(r"\b(?:HDR10|HDR|HLG)\b\+?", filename, re.I)
    dolby_label = re.search(r"\b(?:Dolby[ ._-]*Vision|DoVi|DV)\b", filename, re.I)
    labels = " / ".join(dict.fromkeys(
        ([hdr_label[0]] if hdr_label else []) +
        (["Dolby Vision"] if dolby_label else []) +
        [tag for tag in values(parsed.get("other")) if video_modes(tag)["hdr"]
         and not (tag == "HDR10" and hdr_label and hdr_label[0].upper() == "HDR10+")]
    ))
    modes = video_modes(labels)
    video_codec = next(iter(values(parsed.get("video_codec"))), None)
    video = [{
        "codec": video_codec, "width": width, "height": size, "format": video_codec,
        "bit_rate": None, **modes,
    }] if size or video_codec or modes["hdr"] else []

    layout = next(iter(values(parsed.get("audio_channels"))), None)
    counts = [int(n) for n in layout.split(".") if n.isdigit()] if layout else []
    codecs = values(parsed.get("audio_codec"))
    codec = next(iter(codecs), None)
    languages = values(parsed.get("language"))
    audio = [{
        "codec": codec, "language": str(language) if language else None, "channels": sum(counts) or None,
        "sampling_rate": None, "channel_layout": layout, "profile": " / ".join(codecs) or None,
        "surround": bool(counts and counts[0] > 3), "dolby_atmos": "Dolby Atmos" in codecs,
    } for language in (languages or [None])] if languages or codec or layout else []
    text = [
        {"language": subtitle_language(language), "title": None, "format": None}
        for language in values(parsed.get("subtitle_language"))
    ]
    return {"source": "filename", "video": video, "audio": audio, "text": text}


def has_video(metadata):
    return any(track["width"] and track["height"] for track in metadata["video"])


def mp4_layout(head):
    offset = 0
    while offset + 8 <= len(head):
        size = int.from_bytes(head[offset:offset + 4], "big")
        kind = head[offset + 4:offset + 8]
        header_size = 16 if size == 1 else 8
        if size == 1:
            if offset + 16 > len(head):
                break
            size = int.from_bytes(head[offset + 8:offset + 16], "big")
        if size < header_size:
            break
        if kind == b"moov":
            return offset, offset + size
        offset += size
    return offset, None


async def probe_metadata(client, file):
    head = tail = b""
    tail_start = 0
    ranged = True
    tried_tail = False
    partial = None
    is_mp4 = file["filename"].lower().endswith((".mp4", ".m4v", ".mov"))
    url = file["download_url"]
    for limit in SAMPLE_SIZES:
        start = len(head) if ranged else 0
        data, total, ranged = await read_range(client, url, start, limit)
        head = head[:start] + data
        is_mp4 = is_mp4 or head[4:8] == b"ftyp"
        next_box, moov_end = mp4_layout(head) if is_mp4 else (0, None)
        sample = VideoSample(head, total or len(head), tail, tail_start)
        metadata = await asyncio.to_thread(extract_metadata, sample)
        if has_video(metadata):
            if not moov_end or moov_end <= len(head):
                return metadata
            partial = metadata
        if total is not None and len(head) >= total:
            break

        if (is_mp4 and ranged and not tried_tail and not moov_end and
                (len(head) <= next_box < total or limit == SAMPLE_SIZES[-1])):
            tried_tail = True
            tail_start = max(len(head), next_box if next_box < total else 0, total - SAMPLE_SIZES[-1])
            try:
                tail, _, _ = await read_range(client, url, tail_start, total)
            except Exception:
                tail = b""
            if tail:
                sample = VideoSample(head, total, tail, tail_start)
                metadata = await asyncio.to_thread(extract_metadata, sample)
                if has_video(metadata):
                    return metadata
    return partial


async def analyze_metadata(client, file):
    try:
        metadata = await probe_metadata(client, file)
    except Exception as error:
        logger.warning("Čtení metadat souboru %s selhalo (%s)", file.get("id"), type(error).__name__)
        metadata = None
    return metadata or filename_metadata(file["filename"], file["parsed"])
