"""Optional video-content analysis helpers.

Uploaded media is processed in temporary files only. Nothing in this module writes
to the PEAN AI SQLite database.
"""

from __future__ import annotations

import base64
import json
import subprocess
import tempfile
from pathlib import Path


def extract_video_frames(mp4_bytes: bytes) -> list[dict]:
    """Extract three opening frames and up to five later samples locally."""
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise RuntimeError("Thiếu imageio-ffmpeg. Cài các thư viện trong requirements.txt rồi thử lại.") from exc

    if not mp4_bytes:
        raise ValueError("File MP4 rỗng.")
    if len(mp4_bytes) > 200 * 1024 * 1024:
        raise ValueError("MP4 vượt giới hạn 200 MB.")

    def split_jpegs(data: bytes) -> list[bytes]:
        images = []
        cursor = 0
        while True:
            start = data.find(b"\xff\xd8", cursor)
            if start < 0:
                break
            end = data.find(b"\xff\xd9", start + 2)
            if end < 0:
                break
            images.append(data[start:end + 2])
            cursor = end + 2
        return images

    executable = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory(prefix="pean-video-") as temp_dir:
        video_path = Path(temp_dir) / "input.mp4"
        video_path.write_bytes(mp4_bytes)
        commands = [
            ([executable, "-v", "error", "-i", str(video_path), "-t", "3", "-vf", "fps=1,scale=640:-2", "-frames:v", "3", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], [0, 1, 2]),
            ([executable, "-v", "error", "-ss", "3", "-i", str(video_path), "-vf", "fps=1/12,scale=640:-2", "-frames:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], [3, 15, 27, 39, 51]),
        ]
        frames = []
        for command, timestamps in commands:
            result = subprocess.run(command, capture_output=True, timeout=180, check=False)
            if result.returncode:
                detail = result.stderr.decode("utf-8", errors="replace")[-1000:]
                if not frames:
                    raise RuntimeError(f"Không đọc được video MP4: {detail}")
                continue
            for image_bytes, second in zip(split_jpegs(result.stdout), timestamps):
                encoded = base64.b64encode(image_bytes).decode("ascii")
                frames.append({"second": second, "data_url": f"data:image/jpeg;base64,{encoded}"})
        if not frames:
            raise RuntimeError("Không trích xuất được khung hình từ MP4.")
        return frames


def transcribe_video_audio(mp4_bytes: bytes, api_key: str) -> str:
    """Extract mono MP3 locally, then use OpenAI's speech transcription API."""
    try:
        import imageio_ffmpeg
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("Thiếu OpenAI SDK hoặc imageio-ffmpeg. Cài các thư viện trong requirements.txt.") from exc

    executable = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory(prefix="pean-audio-") as temp_dir:
        video_path = Path(temp_dir) / "input.mp4"
        audio_path = Path(temp_dir) / "audio.mp3"
        video_path.write_bytes(mp4_bytes)
        result = subprocess.run(
            [executable, "-v", "error", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", "-f", "mp3", str(audio_path)],
            capture_output=True, timeout=180, check=False,
        )
        if result.returncode or not audio_path.exists() or audio_path.stat().st_size == 0:
            detail = result.stderr.decode("utf-8", errors="replace")[-1000:]
            raise RuntimeError("Không trích xuất được âm thanh; video có thể không có track tiếng. " + detail)
        if audio_path.stat().st_size > 25 * 1024 * 1024:
            raise ValueError("Âm thanh sau khi nén vẫn vượt giới hạn 25 MB của endpoint phiên âm.")
        with audio_path.open("rb") as audio_file:
            response = OpenAI(api_key=api_key).audio.transcriptions.create(model="gpt-transcribe", file=audio_file)
        return response.text.strip()


ANALYSIS_PROMPT = """Bạn là chuyên gia phân tích nội dung TikTok. Chỉ đưa ra nhận định được hỗ trợ bởi transcript và/hoặc khung hình được gửi kèm. Không suy diễn chủ đề, cảm xúc, CTA, bối cảnh hay nguyên nhân tăng hiệu suất nếu không thấy/nghe trong dữ liệu. Nếu thiếu bằng chứng, ghi 'Chưa đủ dữ liệu'.

Trả về JSON hợp lệ theo cấu trúc:
{
  "hook_3_seconds": {"spoken": "...", "visual": "...", "evidence": "...", "confidence": "Cao|Vừa|Thấp|Chưa đủ dữ liệu"},
  "topic": {"summary": "...", "evidence": "..."},
  "message": {"summary": "...", "evidence": "..."},
  "emotion": {"observed": "...", "evidence": "..."},
  "story_structure": [{"stage": "...", "evidence": "..."}],
  "cta": {"present": true, "text": "...", "evidence": "..."},
  "content_evidence": ["..."],
  "limitations": ["..."]
}

Nếu transcript không có timestamp, hook_3_seconds.spoken chỉ được mô tả là phần mở đầu transcript ước lượng, không khẳng định chính xác mốc 3 giây. Nếu chỉ có khung hình, không bịa lời thoại. Nếu chỉ có transcript, visual phải là 'Chưa đủ dữ liệu'."""


def analyze_video_content(api_key: str, transcript: str, frames: list[dict], model: str = "gpt-5.4-mini") -> dict:
    """Analyze supplied transcript and/or user-uploaded video frames via Responses API."""
    if not transcript.strip() and not frames:
        raise ValueError("Cần transcript hoặc MP4 có thể trích xuất khung hình.")
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("Thiếu OpenAI SDK. Cài các thư viện trong requirements.txt rồi thử lại.") from exc
    content = [{"type": "input_text", "text": ANALYSIS_PROMPT + "\n\nTRANSCRIPT (nếu có):\n" + (transcript.strip() or "Chưa được cung cấp.")}]
    for frame in frames:
        content.append({"type": "input_text", "text": f"Khung hình mẫu khoảng giây {frame['second']} (thứ tự thời gian)."})
        content.append({"type": "input_image", "image_url": frame["data_url"], "detail": "low"})
    response = OpenAI(api_key=api_key).responses.create(
        model=model,
        input=[{"role": "user", "content": content}],
    )
    raw = response.output_text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.startswith("json"):
            raw = raw[4:].strip()
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Mô hình không trả về JSON phân tích hợp lệ.") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Kết quả phân tích không đúng cấu trúc.")
    return result


def synthesize_content_strategy(api_key: str, analyzed_items: list[dict], model: str = "gpt-5.4-mini") -> dict:
    """Find repeated evidence and propose five evidence-linked next-video tests."""
    if len(analyzed_items) < 2:
        raise ValueError("Cần ít nhất hai video đã phân tích để tìm điểm chung.")
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("Thiếu OpenAI SDK. Cài các thư viện trong requirements.txt rồi thử lại.") from exc

    evidence = [{
        "title": item.get("title"),
        "performance": item.get("metrics"),
        "analysis": item.get("analysis"),
    } for item in analyzed_items]
    prompt = """Tổng hợp các phân tích video TikTok được cung cấp. Chỉ khái quát điểm chung nếu xuất hiện trong ít nhất hai video và nêu bằng chứng video cụ thể. Tạo đúng 5 ý tưởng thử nghiệm tiếp theo; mỗi ý tưởng phải dựa trên chủ đề/thông điệp/kiểu hook có bằng chứng trong các video đầu vào. Không khẳng định nguyên nhân thành công, không thêm chủ đề mới, và đánh dấu rõ phần là giả thuyết thử nghiệm. Hook phải dùng tiếng Việt, dàn ý 3-5 bước. Nếu dữ liệu không đủ cho một đề xuất, vẫn nêu giới hạn trong evidence/limitations thay vì bịa.

Chỉ trả JSON hợp lệ:
{"common_patterns":[{"pattern":"...","video_evidence":["..."]}],"next_video_ideas":[{"idea":"...","hook":"...","outline":["..."],"evidence":"...","test_hypothesis":"..."}],"limitations":["..."]}

Đầu vào dữ liệu thật:
""" + json.dumps(evidence, ensure_ascii=False)
    response = OpenAI(api_key=api_key).responses.create(
        model=model,
        input=[{"role": "user", "content": [{"type": "input_text", "text": prompt}]}],
    )
    raw = response.output_text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.startswith("json"):
            raw = raw[4:].strip()
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Mô hình không trả về JSON chiến lược hợp lệ.") from exc
    if not isinstance(result, dict) or not isinstance(result.get("next_video_ideas"), list):
        raise RuntimeError("Kết quả tổng hợp không đúng cấu trúc.")
    return result
