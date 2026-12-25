# محوّل الفيديو: يستقبل أي صيغة من مستخدم مسجّل في Supabase ويعيدها MP4
import json, os, secrets, shutil, subprocess, tempfile, threading, time, urllib.request
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SUPABASE_URL = os.environ['SUPABASE_URL']
SUPABASE_KEY = os.environ['SUPABASE_KEY']
ALLOWED_EMAIL = os.environ['ALLOWED_EMAIL']
ALLOWED_ORIGIN = os.environ['ALLOWED_ORIGIN']
MAX_BYTES = 300 * 1024 * 1024
# صيغ الحاويات المسموحة فقط؛ قوائم التشغيل مثل m3u8 تستطيع قراءة ملفات الخادم
FORMATS = 'mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,asf,flv,mpeg,mpegts,mpegvideo,ogg,gif'
busy = threading.Lock()
# مهام تركيب القالب: تكمل في الخادم حتى لو أغلق المستخدم الصفحة
JOBS = tempfile.mkdtemp()
jobs = {}
KEEP_SECONDS = 6 * 3600


def cleanup():
    for key, job in list(jobs.items()):
        if job['status'] in ('done', 'error') and time.time() - job['time'] > KEEP_SECONDS:
            shutil.rmtree(f'{JOBS}/{key}', ignore_errors=True)
            del jobs[key]


# علامة مائية ترتد داخل المنطقة x: 20..1060 و y: 240..880 (نفس معادلة المعاينة في الموقع)
MOVING = ("overlay=x='20+abs(mod(t*97,2*(1040-w))-(1040-w))'"
          ":y='240+abs(mod(t*71,2*(640-h))-(640-h))':shortest=1")


def compose(key, x, y, w, h):
    folder = f'{JOBS}/{key}'
    mark = os.path.exists(f'{folder}/mark.png')
    with busy:
        jobs[key]['status'] = 'working'
        try:
            subprocess.run([
                'ffmpeg', '-v', 'error',
                '-f', 'lavfi', '-i', 'color=c=0x090d14:s=1080x1350:r=30',
                '-protocol_whitelist', 'file', '-format_whitelist', FORMATS, '-i', f'{folder}/in',
                '-f', 'image2', '-loop', '1', '-i', f'{folder}/template.png',
                *(['-f', 'image2', '-loop', '1', '-i', f'{folder}/mark.png'] if mark else []),
                '-filter_complex',
                f'[1:v:0]scale={w}:{h},setsar=1[v];[0:v][v]overlay={x}:{y}:shortest=1[b];'
                '[b][2:v]overlay=0:0:shortest=1'
                + (f'[t];[t][3:v]{MOVING}' if mark else '') + ',format=yuv420p[out]',
                '-map', '[out]', '-map', '1:a:0?',
                '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23',
                '-c:a', 'aac', '-movflags', '+faststart', f'{folder}/out.mp4'
            ], check=True, timeout=3600)
            jobs[key].update(status='done', time=time.time())
            print(f"job done, {os.path.getsize(f'{folder}/out.mp4')} bytes")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            jobs[key].update(status='error', time=time.time())
            print(f'job failed: {error.__class__.__name__}')
        for name in ('in', 'template.png', 'mark.png'):
            if os.path.exists(f'{folder}/{name}'):
                os.remove(f'{folder}/{name}')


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

    def head(self, status, length, kind, disposition=None):
        self.send_response(status)
        if disposition:
            self.send_header('Content-Disposition', disposition)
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
        # المعرّف العشوائي الطويل هو مفتاح الوصول، حتى يستطيع مدير التنزيلات جلب الملف
        parts = urlsplit(self.path).path.strip('/').split('/')
        if parts[0] not in ('jobs', 'files'):
            return self.reply(200, b'ok')
        job = jobs.get(parts[-1])
        if not job:
            return self.fail(404, 'انتهت صلاحية هذا الفيديو')
        if parts[0] == 'jobs':
            return self.reply(200, json.dumps({'status': job['status']}).encode(), 'application/json')
        if job['status'] != 'done':
            return self.fail(409, 'الفيديو لم يجهز بعد')
        path = f'{JOBS}/{parts[-1]}/out.mp4'
        self.head(200, os.path.getsize(path), 'video/mp4', f'attachment; filename="alzmat-{int(job["time"])}.mp4"')
        with open(path, 'rb') as file:
            shutil.copyfileobj(file, self.wfile)

    def receive(self, path, length):
        with open(path, 'wb') as file:
            while length:
                chunk = self.rfile.read(min(length, 1 << 20))
                if not chunk:
                    raise ConnectionError('انقطع الرفع')
                file.write(chunk)
                length -= len(chunk)

    # الجسم: صورة القالب الشفافة، ثم العلامة المائية إن وجدت، ثم الفيديو الأصلي
    def new_job(self, length):
        query = parse_qs(urlsplit(self.path).query)
        try:
            png, x, y, w, h = (int(query[name][0]) for name in ('png', 'x', 'y', 'w', 'h'))
            mark = int(query.get('mark', ['0'])[0])
        except (KeyError, ValueError):
            return self.fail(400, 'طلب غير صالح')
        if not (0 <= mark <= 2 * 1024 * 1024 and 0 < png + mark < length):
            return self.fail(400, 'طلب غير صالح')
        if not (0 < png < length and 0 < w <= 20000 and 0 < h <= 20000 and abs(x) <= 20000 and abs(y) <= 20000):
            return self.fail(400, 'طلب غير صالح')
        cleanup()
        if sum(job['status'] in ('queued', 'working') for job in jobs.values()) >= 3:
            return self.fail(429, 'هناك فيديوهات قيد التجهيز، أعد المحاولة بعد قليل')
        key = secrets.token_urlsafe(24)
        os.mkdir(f'{JOBS}/{key}')
        self.receive(f'{JOBS}/{key}/template.png', png)
        if mark:
            self.receive(f'{JOBS}/{key}/mark.png', mark)
        self.receive(f'{JOBS}/{key}/in', length - png - mark)
        jobs[key] = {'status': 'queued', 'time': time.time()}
        threading.Thread(target=compose, args=(key, x, y, w, h), daemon=True).start()
        self.reply(200, json.dumps({'id': key}).encode(), 'application/json')

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        if not allowed(self.headers.get('Authorization', '').removeprefix('Bearer ')):
            return self.fail(401, 'سجّل الدخول بحساب مسموح له')
        if not 0 < length <= MAX_BYTES:
            return self.fail(413, 'حجم الفيديو أكبر من 300MB')
        if urlsplit(self.path).path == '/jobs':
            return self.new_job(length)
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
