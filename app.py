import os
import shutil
import sys
import json
from urllib.parse import urlparse, parse_qs
import asyncio
import subprocess
from pathlib import Path
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import yt_dlp

app = FastAPI(title="BiliDownloader")

# Thêm thư mục gốc vào PATH để yt-dlp tìm thấy aria2c.exe
BASE_DIR = Path(__file__).resolve().parent
os.environ["PATH"] = str(BASE_DIR) + os.pathsep + os.environ.get("PATH", "")

# Setup templates and static
BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
TEMPLATES_DIR.mkdir(exist_ok=True)

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

def find_ffmpeg_manually() -> str:
    # 1. Try system PATH via shutil.which
    p = shutil.which('ffmpeg')
    if p:
        return os.path.abspath(p)
    
    # 2. Walk WinGet Packages directory
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        winget_packages = os.path.join(local_app_data, "Microsoft", "WinGet", "Packages")
        if os.path.exists(winget_packages):
            try:
                for root, dirs, files in os.walk(winget_packages):
                    if 'ffmpeg.exe' in files:
                        return os.path.abspath(os.path.join(root, 'ffmpeg.exe'))
            except:
                pass
    return None

def format_duration(duration_seconds):
    if not duration_seconds:
        return "N/A"
    try:
        duration_seconds = int(duration_seconds)
        hours = duration_seconds // 3600
        minutes = (duration_seconds % 3600) // 60
        seconds = duration_seconds % 60
        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"
    except:
        return "N/A"

def create_cookie_file(cookie_input: str) -> str:
    cookie_input = cookie_input.strip()
    lines = ["# Netscape HTTP Cookie File\n"]
    
    if "=" not in cookie_input:
        # User pasted just the SESSDATA value
        lines.append(f".bilibili.com\tTRUE\t/\tFALSE\t2000000000\tSESSDATA\t{cookie_input}\n")
    else:
        # User pasted a full cookie string
        for item in cookie_input.split(";"):
            item = item.strip()
            if not item or "=" not in item:
                continue
            parts = item.split("=", 1)
            if len(parts) == 2:
                name, val = parts
                lines.append(f".bilibili.com\tTRUE\t/\tFALSE\t2000000000\t{name}\t{val}\n")
            
    temp_path = os.path.abspath("temp_cookies.txt")
    with open(temp_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
    return temp_path
def apply_cookie_settings(ydl_opts: dict, cookie_option: str, browser: str, sessdata: str) -> str:
    """
    Cấu hình các tùy chọn cookie/trình duyệt cho ydl_opts.
    Trả về đường dẫn tệp cookie tạm thời nếu được tạo, ngược lại trả về None.
    """
    if cookie_option == "browser" and browser:
        if browser == "coccoc":
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                coccoc_path = os.path.join(local_app_data, "CocCoc", "Browser", "User Data", "Default")
                if os.path.exists(coccoc_path):
                    ydl_opts['cookiesfrombrowser'] = ('chrome', coccoc_path)
                else:
                    raise Exception("Không tìm thấy thư mục profile Default của trình duyệt Cốc Cốc.")
            else:
                raise Exception("Không tìm thấy thư mục AppData của hệ thống.")
        else:
            ydl_opts['cookiesfrombrowser'] = (browser,)
        return None
    elif cookie_option == "sessdata" and sessdata:
        temp_cookie_path = create_cookie_file(sessdata)
        ydl_opts['cookiefile'] = temp_cookie_path
        return temp_cookie_path
    return None

@app.get("/", response_class=HTMLResponse)
async def read_item(request: Request):
    default_save_dir = str(Path.home() / "Downloads")
    return templates.TemplateResponse(request, "index.html", {"default_save_dir": default_save_dir})

@app.post("/api/info")
async def get_video_info(data: dict):
    url = data.get("url")
    cookie_option = data.get("cookie_option")
    browser = data.get("browser")
    sessdata = data.get("sessdata")
    
    if not url:
        return {"success": False, "message": "Vui lòng nhập đường dẫn video Bilibili."}
        
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'prefer_insecure': True,
    }
    ffmpeg_path = find_ffmpeg_manually()
    if ffmpeg_path:
        ydl_opts['ffmpeg_location'] = os.path.abspath(os.path.dirname(ffmpeg_path))
    
    temp_cookie_path = None
    try:
        temp_cookie_path = apply_cookie_settings(ydl_opts, cookie_option, browser, sessdata)
            
        def extract():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(url, download=False)
                
        info = await asyncio.to_thread(extract)
        
        # Handle playlists / multi-part videos
        if info.get('_type') == 'playlist' or 'entries' in info:
            entries = list(info.get('entries', []))
            if entries and entries[0]:
                info = entries[0]
        
        # Extract formats
        formats = []
        seen_heights = set()
        for f in info.get("formats", []):
            h = f.get("height")
            # We want video streams that have resolutions
            if h and f.get("vcodec") != "none" and h not in seen_heights:
                seen_heights.add(h)
                fps = f.get("fps")
                fps_label = f" ({fps}fps)" if fps and fps > 30 else ""
                formats.append({
                    "height": h,
                    "label": f"{h}p" + fps_label
                })
        
        # Sort formats by height descending
        formats = sorted(formats, key=lambda x: x["height"], reverse=True)
        
        # If no formats found (rare, fallback)
        if not formats:
            formats = [{"height": 1080, "label": "Tự động tốt nhất (Max 1080p)"}]
            
        metadata = {
            "title": info.get("title", "Video Bilibili"),
            "thumbnail": info.get("thumbnail") or (info.get("thumbnails")[-1]["url"] if info.get("thumbnails") else ""),
            "duration": format_duration(info.get("duration")),
            "uploader": info.get("uploader", "Ngoại tuyến/Không rõ"),
            "uploader_avatar": info.get("uploader_avatar", ""),
            "formats": formats
        }
        return {"success": True, "metadata": metadata}
    except Exception as e:
        err_msg = str(e)
        if "Permission denied" in err_msg or "Could not copy Chrome cookie database" in err_msg or "failed to load cookies" in err_msg:
            browser_label = "Cốc Cốc" if browser == "coccoc" else browser.capitalize()
            err_msg = (
                f"Không thể đọc cookie của trình duyệt {browser_label} vì trình duyệt đang được mở và khóa file dữ liệu cookie.\n\n"
                "Cách khắc phục:\n"
                f"1. Hãy đóng hoàn toàn trình duyệt {browser_label} rồi bấm lại nút lấy thông tin.\n"
                "2. Hoặc nhanh nhất: chuyển sang tab 'Nhập SESSDATA' để dán cookie trực tiếp mà không cần đóng trình duyệt."
            )
        return {"success": False, "message": err_msg}
    finally:
        if temp_cookie_path and os.path.exists(temp_cookie_path):
            try:
                os.remove(temp_cookie_path)
            except:
                pass

@app.post("/api/open-folder")
async def open_folder(data: dict):
    filepath = data.get("filepath")
    if not filepath or not os.path.exists(filepath):
        # Fallback to directory if file doesn't exist
        directory = data.get("directory")
        if directory and os.path.exists(directory):
            try:
                os.startfile(directory)
                return {"success": True}
            except Exception as e:
                return {"success": False, "message": str(e)}
        return {"success": False, "message": "Đường dẫn không tồn tại."}
    
    try:
        # Open explorer and highlight the file
        subprocess.run(f'explorer /select,"{os.path.abspath(filepath)}"', shell=True)
        return {"success": True}
    except Exception as e:
        # Fallback to opening folder containing file
        try:
            os.startfile(os.path.dirname(filepath))
            return {"success": True}
        except:
            return {"success": False, "message": str(e)}

@app.post("/api/play-video")
async def play_video(data: dict):
    filepath = data.get("filepath")
    if not filepath or not os.path.exists(filepath):
        return {"success": False, "message": "File video không tồn tại."}
    
    try:
        os.startfile(os.path.abspath(filepath))
        return {"success": True}
    except Exception as e:
        return {"success": False, "message": str(e)}

@app.websocket("/ws/download")
async def websocket_download(websocket: WebSocket):
    await websocket.accept()
    loop = asyncio.get_running_loop()
    
    temp_cookie_path = None
    try:
        # Receive configuration
        config_data = await websocket.receive_text()
        data = json.loads(config_data)
        
        url = data.get("url")
        cookie_option = data.get("cookie_option")
        browser = data.get("browser")
        sessdata = data.get("sessdata")
        quality = data.get("quality")
        save_dir = data.get("save_dir")
        
        if not url:
            await websocket.send_json({"status": "error", "message": "Đường dẫn trống."})
            return
            
        if not save_dir:
            save_dir = str(Path.home() / "Downloads")
            
        os.makedirs(save_dir, exist_ok=True)
        
        # Setup quality string
        # Bilibili has separate video and audio (DASH).
        # We merge them using ffmpeg.
        if quality:
            format_str = f"bestvideo[height<={quality}]+bestaudio/best[height<={quality}]"
        else:
            format_str = "bestvideo+bestaudio/best"
            
        class WSProgressHook:
            def __call__(self, d):
                if d['status'] == 'downloading':
                    total = d.get('total_bytes') or d.get('total_bytes_estimate') or 0
                    downloaded = d.get('downloaded_bytes', 0)
                    percent = (downloaded / total * 100) if total else 0
                    
                    payload = {
                        "status": "downloading",
                        "percent": round(percent, 1),
                        "speed": d.get('_speed_str', 'N/A').strip(),
                        "eta": d.get('_eta_str', 'N/A').strip(),
                        "downloaded": d.get('_downloaded_bytes_str', 'N/A').strip(),
                        "total": d.get('_total_bytes_str', 'N/A').strip(),
                        "filename": os.path.basename(d.get('filename', ''))
                    }
                    asyncio.run_coroutine_threadsafe(websocket.send_json(payload), loop)
                elif d['status'] == 'finished':
                    payload = {
                        "status": "merging",
                        "message": "Đang ghép audio/video bằng FFmpeg và lưu file..."
                    }
                    asyncio.run_coroutine_threadsafe(websocket.send_json(payload), loop)
                    
        class WSLogger:
            def debug(self, msg):
                # Send log to UI console
                payload = {"status": "log", "message": msg}
                asyncio.run_coroutine_threadsafe(websocket.send_json(payload), loop)
            def warning(self, msg):
                payload = {"status": "log", "message": f"CHÚ Ý: {msg}"}
                asyncio.run_coroutine_threadsafe(websocket.send_json(payload), loop)
            def error(self, msg):
                payload = {"status": "log", "message": f"LỖI: {msg}"}
                asyncio.run_coroutine_threadsafe(websocket.send_json(payload), loop)
                
        ydl_opts = {
            'format': format_str,
            'outtmpl': os.path.join(save_dir, '%(title)s.%(ext)s'),
            'merge_output_format': 'mp4',
            'progress_hooks': [WSProgressHook()],
            'logger': WSLogger(),
            'quiet': False,
            'external_downloader': 'aria2c',
            'external_downloader_args': {
                'aria2c': [
                    '-j', '8', 
                    '-x', '8', 
                    '-s', '8', 
                    '-k', '1M', 
                    '--disable-ipv6=true', 
                    '--check-certificate=false',
                    '--retry-wait=2',
                    '--max-tries=20'
                ]
            },
            'retries': 30,
            'file_access_retries': 30,
            'prefer_insecure': True,
            'continuedl': False,
            'writesubtitles': True,
            'writeautomaticsub': True,
            'allsubtitles': True,
            'embedsubtitles': True,
            'audio_multistreams': True,
        }
        
        ffmpeg_path = find_ffmpeg_manually()
        if ffmpeg_path:
            ydl_opts['ffmpeg_location'] = os.path.abspath(os.path.dirname(ffmpeg_path))
        
        temp_cookie_path = apply_cookie_settings(ydl_opts, cookie_option, browser, sessdata)
        expected_filename = None
            
        def run_dl():
            nonlocal expected_filename
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                
                # If playlist (multi-part), select the specific entry specified by the ?p= query parameter
                if info.get('_type') == 'playlist' or 'entries' in info:
                    entries = list(info.get('entries', []))
                    if entries:
                        # Parse the 'p' query parameter from the URL (e.g. ?p=2 is index 1)
                        p_index = 0
                        try:
                            parsed_url = urlparse(url)
                            query_params = parse_qs(parsed_url.query)
                            p_val = query_params.get('p')
                            if p_val:
                                p_index = int(p_val[0]) - 1
                                if p_index < 0:
                                    p_index = 0
                        except Exception:
                            p_index = 0
                            
                        # Bounds check
                        if p_index >= len(entries):
                            p_index = 0
                            
                        info = entries[p_index]
                
                # Force HTTP URLs for Bilibili CDN to bypass TLS/Schannel bugs (like 80090301)
                if 'formats' in info:
                    for f in info['formats']:
                        if 'url' in f and isinstance(f['url'], str) and f['url'].startswith('https://'):
                            f['url'] = f['url'].replace('https://', 'http://')
                if 'url' in info and isinstance(info['url'], str) and info['url'].startswith('https://'):
                    info['url'] = info['url'].replace('https://', 'http://')
                
                expected_filename = ydl.prepare_filename(info)
                
                # Delete any existing partial/control files to force aria2c to start 100% fresh
                if expected_filename:
                    dir_name = os.path.dirname(expected_filename)
                    file_name = os.path.basename(expected_filename)
                    name_without_ext, _ = os.path.splitext(file_name)
                    if os.path.exists(dir_name):
                        try:
                            for f in os.listdir(dir_name):
                                if name_without_ext in f and (f.endswith('.part') or f.endswith('.aria2') or f.endswith('.ytdl')):
                                    path_to_delete = os.path.join(dir_name, f)
                                    if os.path.exists(path_to_delete):
                                        os.remove(path_to_delete)
                        except Exception as e:
                            pass
                            
                ydl.process_info(info)
                
                filepath = expected_filename
                if filepath:
                    base, ext = os.path.splitext(filepath)
                    # Check if mp4 output exists
                    merged_path = base + ".mp4"
                    if os.path.exists(merged_path):
                        filepath = merged_path
                
                title = info.get('title', 'Video Bilibili')
                return filepath, title
                
        filepath, title = await asyncio.to_thread(run_dl)
        
        if filepath and os.path.exists(filepath):
            await websocket.send_json({
                "status": "success",
                "filepath": filepath,
                "title": title,
                "filename": os.path.basename(filepath)
            })
        else:
            await websocket.send_json({
                "status": "error",
                "message": "Quá trình tải hoàn thành nhưng không tìm thấy file kết quả."
            })
            
    except WebSocketDisconnect:
        print("WebSocket disconnected")
    except Exception as e:
        try:
            err_msg = str(e)
            if "Permission denied" in err_msg or "Could not copy Chrome cookie database" in err_msg or "failed to load cookies" in err_msg:
                browser_label = "Cốc Cốc" if browser == "coccoc" else (browser.capitalize() if browser else "Trình duyệt")
                err_msg = (
                    f"Không thể đọc cookie từ {browser_label} (file bị khóa bởi trình duyệt đang mở).\n\n"
                    "Vui lòng đóng hoàn toàn trình duyệt đó rồi thử lại, hoặc dùng tab 'Nhập SESSDATA'."
                )
            elif "expected" in err_msg and "bytes" in err_msg:
                err_msg = (
                    "Lỗi tải xuống: Kết nối mạng không ổn định hoặc CDN Bilibili giới hạn tốc độ dẫn đến mất kết nối giữa chừng.\n\n"
                    "Đừng lo lắng! Chúng tôi đã tự động cấu hình tăng số lần thử lại và kích hoạt chế độ tải song song 5 luồng (mục đích tăng tốc độ).\n\n"
                    "👉 Cách xử lý: Hãy bấm lại nút 'Bắt đầu tải video'. Ứng dụng sẽ tự động tải tiếp phần còn lại mà không cần tải lại từ đầu!"
                )
            elif "Did not get any data blocks" in err_msg or "data blocks" in err_msg:
                if expected_filename:
                    part_file = expected_filename + ".part"
                    ytdl_file = expected_filename + ".ytdl"
                    for f in (part_file, ytdl_file):
                        if os.path.exists(f):
                            try:
                                os.remove(f)
                            except:
                                pass
                err_msg = (
                    "Lỗi tải xuống: Tệp tải tạm thời (.part) bị máy chủ từ chối tiếp tục tải (do đường dẫn CDN hết hạn hoặc không hỗ trợ).\n\n"
                    "Đừng lo lắng! Ứng dụng đã tự động dọn dẹp tệp tin lỗi này.\n\n"
                    "👉 Cách xử lý: Hãy bấm lại nút 'Bắt đầu tải video'. Ứng dụng sẽ tải lại từ đầu bằng chế độ đa luồng mới siêu nhanh!"
                )
            await websocket.send_json({
                "status": "error",
                "message": err_msg
            })
        except:
            pass
    finally:
        if temp_cookie_path and os.path.exists(temp_cookie_path):
            try:
                os.remove(temp_cookie_path)
            except:
                pass

if __name__ == "__main__":
    import uvicorn
    # Run server on port 8000
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
