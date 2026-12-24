# محوّل الفيديو: يستقبل أي صيغة من مستخدم مسجّل في Supabase ويعيدها MP4
import json, os, shutil, subprocess, tempfile, threading, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SUPABASE_URL = os.environ['SUPABASE_URL']
SUPABASE_KEY = os.environ['SUPABASE_KEY']
ALLOWED_EMAIL = os.environ['ALLOWED_EMAIL']
ALLOWED_ORIGIN = os.environ['ALLOWED_ORIGIN']
MAX_BYTES = 300 * 1024 * 1024
# صيغ الحاويات المسموحة فقط؛ قوائم التشغيل مثل m3u8 تستطيع قراءة ملفات الخادم
FORMATS = 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpeg,mpegts,mpegvideo,ogg,gif'
busy = threading.Lock()


def allowed(token):
    request = urllib.request.Request(
        f'{SUPABASE_URL}/auth/v1/user',
        headers={'apikey': SUPABASE_KEY, 'Authorization': f'Bearer {token}'})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response).get('email') == ALLOWED_EMAIL
    except (OSError, ValueError):
        return False


class Handler(BaseHTTPRequestHandler):
    timeout = 120

    def reply(self, status, body=b'', kind='text/plain; charset=utf-8'):
        self.head(status, len(body), kind)
        self.wfile.write(body)

    def head(self, status, length, kind):
        self.send_response(status)
        self.send_header('Access-Control-Allow-Origin', ALLOWED_ORIGIN)
        self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type')
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(length))
        self.end_headers()

    def fail(self, status, text):
        self.reply(status, text.encode())

    def do_OPTIONS(self):
        self.reply(204)

    def do_GET(self):
        self.reply(200, b'ok')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        if not allowed(self.headers.get('Authorization', '').removeprefix('Bearer ')):
            return self.fail(401, 'سجّل الدخول بحساب مسموح له')
        if not 0 < length <= MAX_BYTES:
            return self.fail(413, 'حجم الفيديو أكبر من 300MB')
        if not busy.acquire(blocking=False):
            return self.fail(429, 'المحوّل مشغول، أعد المحاولة بعد قليل')
        try:
            with tempfile.TemporaryDirectory() as folder:
                source, target = f'{folder}/in', f'{folder}/out.mp4'
                with open(source, 'wb') as file:
                    left = length
                    while left:
                        chunk = self.rfile.read(min(left, 1 << 20))
                        if not chunk:
                            return
                        file.write(chunk)
                        left -= len(chunk)
                subprocess.run([
                    'ffmpeg', '-v', 'error', '-protocol_whitelist', 'file',
                    '-format_whitelist', FORMATS, '-i', source,
                    '-map', '0:v:0', '-map', '0:a:0?',
                    '-vf', "scale='min(1920,iw)':'min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-movflags', '+faststart', '-fs', str(MAX_BYTES * 2), target
                ], check=True, timeout=800)
                duration = subprocess.run(
                    ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', target],
                    capture_output=True, text=True).stdout.strip()
                print(f'converted {length} bytes, duration {duration}s')
                # إرسال على دفعات حتى لا يُحمَّل الملف كله في الذاكرة
                self.head(200, os.path.getsize(target), 'video/mp4')
                with open(target, 'rb') as file:
                    shutil.copyfileobj(file, self.wfile)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            self.fail(422, 'تعذر تحويل هذا الملف')
        finally:
            busy.release()


ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', 8080))), Handler).serve_forever()
