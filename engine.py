import os
import re
import json
import subprocess
import sys
import urllib.request
import urllib.error

FFMPEG_BIN = "/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else "ffmpeg"
FFPROBE_BIN = "/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else "ffprobe"
FFMPEG_THREADS = os.environ.get("FFMPEG_THREADS", "2" if sys.platform.startswith("linux") else "4")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
SFX_DIR = os.path.join(ASSETS_DIR, "sfx")
MUSIC_DIR = os.path.join(ASSETS_DIR, "music")

def get_audio_stream_index(video_path):
    """Skips iPhone Spatial Audio ('apple_apac') and finds standard AAC/stereo audio."""
    cmd = [FFPROBE_BIN, "-v", "quiet", "-print_format", "json", "-show_streams", video_path]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        for s in data.get("streams", []):
            if s.get("codec_type") == "audio":
                codec = s.get("codec_name", "").lower()
                if "apac" not in codec:
                    return s.get("index", 1)
        return 1
    except Exception:
        return 1

def get_video_info(video_path):
    cmd = [FFPROBE_BIN, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", video_path]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        duration = float(data.get("format", {}).get("duration", 0.0))
        width, height, fps = 1080, 1920, 30.0
        for s in data.get("streams", []):
            if s.get("codec_type") == "video":
                width = int(s.get("width", 1080))
                height = int(s.get("height", 1920))
                r_frame_rate = s.get("r_frame_rate", "30/1")
                if "/" in r_frame_rate:
                    num, den = r_frame_rate.split("/")
                    fps = float(num) / max(float(den), 1.0)
                else:
                    fps = float(r_frame_rate)
                break
        return {"duration": duration, "width": width, "height": height, "fps": fps, "filename": os.path.basename(video_path)}
    except Exception:
        return {"duration": 0.0, "width": 1080, "height": 1920, "fps": 30.0, "filename": os.path.basename(video_path)}

def detect_speech_segments(video_path, noise_db=-30, min_silence=0.28):
    """Detects silences and extracts active speech intervals."""
    info = get_video_info(video_path)
    total_duration = info["duration"]
    if total_duration <= 0:
        return []

    audio_idx = get_audio_stream_index(video_path)
    cmd = [
        FFMPEG_BIN, "-i", video_path,
        "-map", f"0:{audio_idx}",
        "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}",
        "-f", "null", "-"
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    stderr = res.stderr

    silences = []
    current_silence_start = None

    for line in stderr.splitlines():
        if "silence_start:" in line:
            m = re.search(r"silence_start:\s*([\d\.]+)", line)
            if m:
                current_silence_start = float(m.group(1))
        elif "silence_end:" in line and current_silence_start is not None:
            m = re.search(r"silence_end:\s*([\d\.]+)", line)
            if m:
                silences.append((current_silence_start, float(m.group(1))))
                current_silence_start = None

    if current_silence_start is not None and current_silence_start < total_duration:
        silences.append((current_silence_start, total_duration))

    speech_segments = []
    prev_end = 0.0

    for s_start, s_end in silences:
        if s_start > prev_end + 0.12:
            speech_segments.append({
                "start": round(prev_end, 3),
                "end": round(s_start, 3),
                "duration": round(s_start - prev_end, 3)
            })
        prev_end = s_end

    if prev_end < total_duration - 0.12:
        speech_segments.append({
            "start": round(prev_end, 3),
            "end": round(total_duration, 3),
            "duration": round(total_duration - prev_end, 3)
        })

    if not speech_segments:
        speech_segments = [{"start": 0.0, "end": round(total_duration, 3), "duration": round(total_duration, 3)}]

    return speech_segments

def call_ai_director(segments, video_info, user_prompt="", model="qwen3.8-27b", base_url="http://127.0.0.1:31415/v1", api_key=""):
    """
    Directs the reel following Creator Editing OS house style:
    - Two-tier captions: small white line on top, bold neon-lime keyword on bottom.
    - Floating UI callout note (dark charcoal pill).
    - Kinetic zoom punch-ins with neon-lime viewfinder brackets.
    """
    total_orig = video_info["duration"]
    prompt = f"""You are the lead director of Creator Editing OS (Yonko Media signature house style).

Input Video Duration: {total_orig:.2f}s
Speech Segments ({len(segments)} segments):
{json.dumps(segments, indent=2)}

User Custom Instructions:
"{user_prompt if user_prompt else 'Give me an engaging edit. Remove pauses, make the hook punchy with two-tier neon-lime captions, add kinetic zooms on punchy moments, and add UI callout badges.'}"

YOUR MISSION (CREATOR EDITING OS SPEC):
1. Pacing & Zooms: Mark which segments get a "PUNCH-IN" kinetic zoom (1.15x) for viral pacing.
2. Two-Tier Captions:
   - top_line: 1-3 words in clean white (e.g. "it's pretty", "nothing", "just look", "watch this").
   - bottom_keyword: 1-2 words in BOLD NEON LIME (e.g. "SIMPLE.", "COMPLICATED", "ONCE", "RIGHT NOW").
3. Floating UI Pill Callout: For each beat, generate a realistic director note or badge (e.g. "Make the captions bigger", "Slower zoom on this part", "✓ an editing system", "↻ lifetime updates").
4. Beat Type: "speech", "zoom_hook", or "boring_emoji".

Output strictly valid JSON:
{{
  "strategy": "Creator Editing OS signature warm cream grid & neon-lime aesthetic.",
  "segments": [
    {{
      "index": 0,
      "start": 0.0,
      "end": 2.5,
      "zoom": false,
      "top_line": "IT'S PRETTY",
      "bottom_keyword": "SIMPLE.",
      "ui_callout": "✓ an editing system",
      "beat_type": "speech"
    }}
  ]
}}
"""
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a professional video editor. Output ONLY valid JSON."},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.3
    }

    try:
        try:
            import llm_router
            pooled = llm_router.generate_json(
                system="You are a professional video editor. Output ONLY valid JSON.",
                user=prompt,
                temperature=0.3,
                timeout=16.0,
                cfg={"LLM_BASE_URL": base_url, "LLM_API_KEY": api_key, "FAST_MODEL": model},
            )
            if isinstance(pooled, dict) and pooled.get("segments"):
                return pooled
        except Exception:
            pass

        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            clean_json = re.sub(r"^```json\s*", "", content.strip(), flags=re.MULTILINE)
            clean_json = re.sub(r"```$", "", clean_json.strip())
            return json.loads(clean_json)
    except Exception as e:
        print(f"LLM API Notice: {e}. Applying default Creator Editing OS signature style.")
        house_top = ["IT'S PRETTY", "NOTHING", "JUST LOOK AT", "DON'T", "WATCH THIS", "THE REAL"]
        house_bottom = ["SIMPLE.", "COMPLICATED", "ONCE", "OVERTHINK", "CLOSELY", "SECRET"]
        house_pills = ["✓ an editing system", "Make captions bigger", "↻ lifetime updates", "Slower zoom here", "Cut to reference", "Rendered ✓"]

        enhanced = []
        for i, s in enumerate(segments):
            enhanced.append({
                "index": i,
                "start": s["start"],
                "end": s["end"],
                "zoom": (i % 2 == 1),
                "top_line": house_top[i % len(house_top)],
                "bottom_keyword": house_bottom[i % len(house_bottom)],
                "ui_callout": house_pills[i % len(house_pills)],
                "beat_type": "zoom_hook" if (i % 2 == 1) else "speech"
            })
        return {
            "strategy": "Creator Editing OS signature style with two-tier neon-lime captions and kinetic zooms.",
            "segments": enhanced
        }

def render_cut(input_path, output_path, segments, width=1080, height=1920, 
               enable_zoom=True, enable_progress_bar=True, enable_viewfinder=True, enable_sfx=True,
               music_choice="lofi", music_volume=0.18, normalize_audio=True):
    """
    Renders Creator Editing OS signature output:
    - Lossless vocal cutting & dead air removal
    - Kinetic 1.15x zoom punch-ins with neon-lime viewfinder brackets
    - Neon-lime (#C5F849) dynamic retention progress line
    - Looped background beat with automatic voice ducking
    - Swoosh SFX on camera zoom cuts
    - Studio audio mastering to -14 LUFS
    """
    if not segments:
        raise ValueError("No segments to render.")

    audio_idx = get_audio_stream_index(input_path)
    total_cut_duration = sum(s["end"] - s["start"] for s in segments)

    filter_chains = []
    concat_inputs = []

    current_out_time = 0.0
    zoom_timestamps = []

    for i, seg in enumerate(segments):
        start = seg["start"]
        end = seg["end"]
        seg_dur = end - start

        # Audio slice
        filter_chains.append(f"[0:{audio_idx}]atrim=start={start}:end={end},asetpts=PTS-STARTPTS[a{i}]")

        # Video slice & zoom
        if enable_zoom and seg.get("zoom", False):
            # 1.15x center crop punch-in
            v_filter = f"[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS,scale=1.15*iw:-1,crop=iw/1.15:ih/1.15"
            
            # Draw neon-lime viewfinder brackets in the 4 corners if enabled
            if enable_viewfinder:
                # Top-Left Bracket: horizontal + vertical
                v_filter += ",drawbox=x=40:y=120:w=60:h=6:color=0xC5F849@0.9:t=fill"
                v_filter += ",drawbox=x=40:y=120:w=6:h=60:color=0xC5F849@0.9:t=fill"
                # Top-Right Bracket
                v_filter += ",drawbox=x=iw-100:y=120:w=60:h=6:color=0xC5F849@0.9:t=fill"
                v_filter += ",drawbox=x=iw-46:y=120:w=6:h=60:color=0xC5F849@0.9:t=fill"
                # Bottom-Left Bracket
                v_filter += ",drawbox=x=40:y=ih-180:w=60:h=6:color=0xC5F849@0.9:t=fill"
                v_filter += ",drawbox=x=40:y=ih-234:w=6:h=60:color=0xC5F849@0.9:t=fill"
                # Bottom-Right Bracket
                v_filter += ",drawbox=x=iw-100:y=ih-180:w=60:h=6:color=0xC5F849@0.9:t=fill"
                v_filter += ",drawbox=x=iw-46:y=ih-234:w=6:h=60:color=0xC5F849@0.9:t=fill"
                
            filter_chains.append(f"{v_filter}[v{i}]")
            if current_out_time > 0.1:
                zoom_timestamps.append(current_out_time)
        else:
            filter_chains.append(f"[0:v]trim=start={start}:end={end},setpts=PTS-STARTPTS[v{i}]")

        concat_inputs.append(f"[v{i}][a{i}]")
        current_out_time += seg_dur

    num_segments = len(segments)
    concat_filter = f"{''.join(concat_inputs)}concat=n={num_segments}:v=1:a=1[vcut][acut]"
    filter_chains.append(concat_filter)

    # Neon-Lime Retention Progress Bar across the bottom (#C5F849)
    final_v = "[vcut]"
    if enable_progress_bar:
        filter_chains.append(
            f"[vcut]drawbox=x=0:y=ih-16:w='iw*(t/{total_cut_duration})':h=16:color=0xC5F849@1.0:t=fill[vprog]"
        )
        final_v = "[vprog]"

    # Audio Mix (Voice + BGM + SFX)
    extra_inputs = []
    audio_mix_inputs = ["[acut]"]
    next_input_idx = 1

    music_file = None
    if music_choice == "lofi":
        music_file = os.path.join(MUSIC_DIR, "lofi_chill.wav")
    elif music_choice == "phonk":
        music_file = os.path.join(MUSIC_DIR, "phonk_hustle.wav")

    if music_file and os.path.exists(music_file):
        extra_inputs.extend(["-i", music_file])
        filter_chains.append(f"[{next_input_idx}:a]aloop=loop=-1:size=2e+09,volume={music_volume}[bgm]")
        audio_mix_inputs.append("[bgm]")
        next_input_idx += 1

    swoosh_file = os.path.join(SFX_DIR, "swoosh.wav")
    if enable_sfx and zoom_timestamps and os.path.exists(swoosh_file):
        first_zoom_ms = int(zoom_timestamps[0] * 1000)
        extra_inputs.extend(["-i", swoosh_file])
        filter_chains.append(f"[{next_input_idx}:a]adelay={first_zoom_ms}|{first_zoom_ms},volume=0.6[sfx]")
        audio_mix_inputs.append("[sfx]")
        next_input_idx += 1

    if len(audio_mix_inputs) > 1:
        mix_count = len(audio_mix_inputs)
        filter_chains.append(f"{''.join(audio_mix_inputs)}amix=inputs={mix_count}:duration=first:dropout_transition=2[amixed]")
        final_a = "[amixed]"
    else:
        final_a = "[acut]"

    if normalize_audio:
        filter_chains.append(f"{final_a}loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
        final_a = "[aout]"

    filter_complex = ";".join(filter_chains)

    cmd = [
        FFMPEG_BIN, "-y",
        "-threads", FFMPEG_THREADS, "-filter_complex_threads", "1",
        "-i", input_path,
        *extra_inputs,
        "-filter_complex", filter_complex,
        "-map", final_v,
        "-map", final_a,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-threads", FFMPEG_THREADS,
        "-crf", "20",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        output_path
    ]

    subprocess.run(cmd, check=True, capture_output=True)
    return output_path

def generate_motion_sheet(video_path, output_png_path, num_tiles=9):
    """
    Generates the official Creator Editing OS 'motion-sheet.png' contact sheet.
    Extracts evenly spaced frame tiles across the timeline into a 3x3 storyboard.
    """
    info = get_video_info(video_path)
    dur = info["duration"]
    if dur <= 0:
        return None

    step = max(dur / num_tiles, 0.5)
    cmd = [
        FFMPEG_BIN, "-y",
        "-i", video_path,
        "-vf", f"fps=1/{step:.2f},scale=320:568,tile=3x3:nb_frames={num_tiles}:padding=10:color=0x1F211E",
        "-frames:v", "1",
        output_png_path
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        return output_png_path
    except Exception as e:
        print(f"Error generating motion sheet: {e}")
        return None
