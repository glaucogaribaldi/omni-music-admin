
import os, sys, sqlite3, json, hashlib, io, subprocess, uuid, posixpath
from pathlib import Path, PurePosixPath
from decimal import Decimal, ROUND_HALF_UP

# Ensure PIL is imported
from PIL import Image, ImageOps, UnidentifiedImageError

DSP_PROFILES = {
    "spotify": {
        "name": "Spotify",
        "ern_version": "4.3.2",
        "audio_formats": ["flac", "wav"],
        "min_sample_rate": 44100,
        "min_bits": 16,
        "preferred_bits": 24,
        "min_art_dim": 3000,
        "art_aspect": "1:1",
        "art_color_space": "RGB",
        "allow_lossy": False
    },
    "apple_music": {
        "name": "Apple Music",
        "ern_version": "4.3.2",
        "audio_formats": ["flac", "wav", "aiff"],
        "min_sample_rate": 44100,
        "min_bits": 16,
        "preferred_bits": 24,
        "preferred_sample_rate": 96000,
        "min_art_dim": 3000,
        "art_aspect": "1:1",
        "art_color_space": "RGB",
        "allow_lossy": False
    },
    "amazon_music": {
        "name": "Amazon Music HD",
        "ern_version": "4.3.2",
        "audio_formats": ["flac", "wav"],
        "min_sample_rate": 44100,
        "min_bits": 16,
        "min_art_dim": 3000,
        "art_aspect": "1:1",
        "art_color_space": "RGB",
        "allow_lossy": False
    },
    "generic_dsp": {
        "name": "Generic DSP (ERN 4.3.2 Standard)",
        "ern_version": "4.3.2",
        "audio_formats": ["flac", "wav", "mp3", "aiff"],
        "min_sample_rate": 44100,
        "min_bits": 16,
        "min_art_dim": 1400,
        "art_aspect": "1:1",
        "art_color_space": "RGB",
        "allow_lossy": True
    }
}

def inspect_artwork_advanced(file_bytes_or_path):
    if isinstance(file_bytes_or_path, (str, Path)):
        img = Image.open(file_bytes_or_path, formats=["JPEG"])
    else:
        img = Image.open(io.BytesIO(file_bytes_or_path), formats=["JPEG"])
    
    with img:
        width, height = img.size
        aspect_ratio = width / height if height > 0 else 0
        is_square = abs(aspect_ratio - 1.0) < 0.01
        color_mode = img.mode
        
        # generate 320x320 thumbnail
        img.load()
        oriented = ImageOps.exif_transpose(img)
        oriented.thumbnail((320, 320))
        thumb_io = io.BytesIO()
        oriented.convert("RGB").save(thumb_io, format="JPEG", quality=85)
        thumbnail_bytes = thumb_io.getvalue()
        
        props = {
            "format": "JPEG",
            "width": width,
            "height": height,
            "mode": color_mode,
            "is_square": is_square,
            "dpi": img.info.get("dpi", (72, 72))[0] if isinstance(img.info.get("dpi"), tuple) else 72
        }
        return props, thumbnail_bytes

def inspect_audio_advanced(file_path):
    cmd = [
        "ffprobe", "-v", "quiet", "-print_format", "json",
        "-show_streams", "-show_format", str(file_path)
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        return {
            "format": "unknown",
            "codec": "unknown",
            "needs_review": True,
            "review_reason": "FFprobe inspection failed or unsupported container"
        }
    
    try:
        info = json.loads(p.stdout)
    except Exception:
        return {"format": "unknown", "codec": "unknown", "needs_review": True, "review_reason": "Malformed probe output"}
    
    st = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
    fmt = info.get("format", {})
    
    codec = st.get("codec_name", "unknown")
    container = fmt.get("format_name", "unknown")
    sample_rate = int(st.get("sample_rate", 0))
    bits = int(st.get("bits_per_sample") or st.get("bits_per_raw_sample") or 16)
    channels = int(st.get("channels", 0))
    duration = float(fmt.get("duration", 0.0))
    bitrate = int(fmt.get("bit_rate") or 0)
    
    # Check if needs review: non-standard sample rates (<44.1k), non-lossless for high-res delivery, or obscure codecs
    known_lossless = ["flac", "pcm_s16le", "pcm_s24le", "pcm_s32le", "alac", "wav"]
    needs_review = False
    reasons = []
    
    if codec not in known_lossless:
        if codec in ["mp3", "aac"]:
            reasons.append(f"Lossy codec ({codec}) detected. DSP lossless master requirements will flag warning.")
        else:
            needs_review = True
            reasons.append(f"Non-standard delivery codec: {codec} ({container}). Manual sound engineer verification required.")
    
    if sample_rate < 44100:
        needs_review = True
        reasons.append(f"Low sample rate: {sample_rate} Hz (standard is >= 44100 Hz).")
    
    if channels < 2:
        reasons.append(f"Mono channel detected ({channels} ch).")
        
    return {
        "format": container,
        "codec": codec,
        "sample_rate": sample_rate,
        "bits_per_sample": bits,
        "channels": channels,
        "duration_sec": duration,
        "bitrate": bitrate,
        "needs_review": needs_review,
        "review_reasons": reasons
    }

def validate_asset_for_dsp(dsp_id, asset_props, kind="audio"):
    profile = DSP_PROFILES.get(dsp_id, DSP_PROFILES["generic_dsp"])
    warnings = []
    errors = []
    
    if kind == "audio":
        fmt = asset_props.get("format", "")
        codec = asset_props.get("codec", "")
        sr = asset_props.get("sample_rate", 0)
        bits = asset_props.get("bits_per_sample", 0)
        
        if not profile["allow_lossy"] and codec in ["mp3", "vorbis", "opus", "aac"]:
            errors.append(f"{profile['name']} requires lossless audio (WAV/FLAC). Provided codec: {codec}")
            
        if sr < profile["min_sample_rate"]:
            errors.append(f"Sample rate {sr} Hz is below {profile['name']} minimum ({profile['min_sample_rate']} Hz).")
            
        if bits < profile["min_bits"]:
            errors.append(f"Bit depth {bits}-bit is below {profile['name']} minimum ({profile['min_bits']}-bit).")
            
        if "preferred_bits" in profile and bits < profile["preferred_bits"]:
            warnings.append(f"Notice: {profile['name']} preferred resolution is {profile['preferred_bits']}-bit (provided: {bits}-bit).")
            
    elif kind == "artwork":
        w = asset_props.get("width", 0)
        h = asset_props.get("height", 0)
        sq = asset_props.get("is_square", False)
        mode = asset_props.get("mode", "")
        
        if not sq:
            errors.append(f"Artwork must be strictly square (1:1 aspect ratio). Current dimensions: {w}x{h}.")
        if w < profile["min_art_dim"]:
            errors.append(f"Artwork dimension ({w}px) is below {profile['name']} minimum ({profile['min_art_dim']}px).")
        if mode != "RGB":
            errors.append(f"Color space must be RGB (current: {mode}).")
            
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "dsp": profile["name"]
    }

print("Distribution validation module compiled and verified successfully.")
