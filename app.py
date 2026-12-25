import cv2
import os
import queue
import subprocess
import tempfile
import time
import threading
from datetime import datetime
from flask import Flask, render_template, Response, jsonify, request
from PIL import Image
from apscheduler.schedulers.background import BackgroundScheduler
import logging

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

MEDIA_DIR = os.path.join(os.path.dirname(__file__), 'static', 'media')
os.makedirs(MEDIA_DIR, exist_ok=True)

# --- Camera thread ---

class CameraStream:
    def __init__(self, device=0):
        self.device = device
        self.lock = threading.Lock()
        self.cap = None
        self.frame = None
        self.running = False
        self._thread = None

    def start(self):
        self.cap = cv2.VideoCapture(self.device)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        self.running = True
        self._thread = threading.Thread(target=self._grab, daemon=True)
        self._thread.start()

    def _grab(self):
        while self.running:
            ret, frame = self.cap.read()
            if ret:
                with self.lock:
                    self.frame = frame
            time.sleep(0.03)

    def read(self):
        with self.lock:
            return self.frame.copy() if self.frame is not None else None

    def stop(self):
        self.running = False
        if self.cap:
            self.cap.release()


cam = CameraStream()
cam.start()

# --- NAS upload ---
# Captures are copied to an SMB share with `smbclient`. Settings come from
# the environment (see nas.env.example); uploads are off when unset.

NAS_HOST = os.environ.get('NAS_HOST', '')
NAS_SHARE = os.environ.get('NAS_SHARE', '')
NAS_DIR = os.environ.get('NAS_DIR', '').strip('/')
NAS_USER = os.environ.get('NAS_USER', '')
NAS_PASSWORD = os.environ.get('NAS_PASSWORD', '')
NAS_DOMAIN = os.environ.get('NAS_DOMAIN', '')
NAS_ENABLED = bool(NAS_HOST and NAS_SHARE and NAS_USER)
NAS_RESCAN_SECONDS = 600
UPLOADED_LIST = os.path.join(MEDIA_DIR, '.nas_uploaded')


class NasUploader:
    def __init__(self):
        self.queue = queue.Queue()
        self.lock = threading.Lock()
        self.uploaded = set()
        self.queued = set()
        self.dir_ready = False
        self.last_error = None
        self.last_upload = None
        if os.path.exists(UPLOADED_LIST):
            with open(UPLOADED_LIST) as f:
                self.uploaded = {line.strip() for line in f if line.strip()}

    def start(self):
        threading.Thread(target=self._work, daemon=True).start()
        threading.Thread(target=self._rescan, daemon=True).start()

    def enqueue(self, filename):
        if not NAS_ENABLED:
            return
        with self.lock:
            if filename in self.uploaded or filename in self.queued:
                return
            self.queued.add(filename)
        self.queue.put(filename)

    def _rescan(self):
        # Picks up scheduled captures and retries anything that failed.
        while True:
            for f in sorted(os.listdir(MEDIA_DIR)):
                if f.endswith(('.jpg', '.gif')):
                    self.enqueue(f)
            time.sleep(NAS_RESCAN_SECONDS)

    def _smbclient(self, command, directory=None):
        with tempfile.NamedTemporaryFile('w', suffix='.auth') as auth:
            auth.write(f'username = {NAS_USER}\npassword = {NAS_PASSWORD}\n')
            if NAS_DOMAIN:
                auth.write(f'domain = {NAS_DOMAIN}\n')
            auth.flush()
            cmd = ['smbclient', f'//{NAS_HOST}/{NAS_SHARE}', '-A', auth.name]
            if directory:
                cmd += ['-D', directory]
            cmd += ['-c', command]
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            except FileNotFoundError:
                return 'smbclient is not installed'
            except subprocess.TimeoutExpired:
                return 'smbclient timed out'
        out = (res.stdout + res.stderr).strip()
        if res.returncode != 0 or 'NT_STATUS' in out:
            return out.splitlines()[-1] if out else f'smbclient exited {res.returncode}'
        return None

    def _ensure_dir(self):
        if self.dir_ready or not NAS_DIR:
            return
        path = ''
        for part in NAS_DIR.split('/'):
            path = f'{path}/{part}' if path else part
            self._smbclient(f'mkdir "{path}"')  # fails harmlessly if it exists
        self.dir_ready = True

    def _upload(self, filename):
        filepath = os.path.join(MEDIA_DIR, filename)
        if not os.path.exists(filepath):
            return None
        self._ensure_dir()
        return self._smbclient(f'put "{filepath}" "{filename}"', NAS_DIR or None)

    def _work(self):
        while True:
            filename = self.queue.get()
            err = self._upload(filename)
            with self.lock:
                self.queued.discard(filename)
                if err:
                    self.last_error = err
                    self.dir_ready = False
                else:
                    self.last_error = None
                    self.uploaded.add(filename)
                    self.last_upload = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    with open(UPLOADED_LIST, 'a') as f:
                        f.write(filename + '\n')
            if err:
                app.logger.warning('NAS upload failed for %s: %s', filename, err)
            else:
                app.logger.info('NAS upload ok: %s', filename)

    def status(self):
        with self.lock:
            return {
                'enabled': NAS_ENABLED,
                'target': f'//{NAS_HOST}/{NAS_SHARE}/{NAS_DIR}' if NAS_ENABLED else None,
                'uploaded': len(self.uploaded),
                'pending': len(self.queued),
                'last_upload': self.last_upload,
                'last_error': self.last_error,
            }


nas = NasUploader()
if NAS_ENABLED:
    nas.start()

# --- Capture helpers ---

def save_photo():
    frame = cam.read()
    if frame is None:
        return None, 'Camera not ready'
    filename = datetime.now().strftime('photo_%Y%m%d_%H%M%S.jpg')
    filepath = os.path.join(MEDIA_DIR, filename)
    cv2.imwrite(filepath, frame)
    nas.enqueue(filename)
    return filename, None


def save_gif(duration=3, fps=8):
    """Capture `duration` seconds at `fps` and save as animated GIF."""
    frames = []
    interval = 1.0 / fps
    count = duration * fps

    for _ in range(count):
        frame = cam.read()
        if frame is not None:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            h, w = rgb.shape[:2]
            img = Image.fromarray(cv2.resize(rgb, (w // 2, h // 2)))
            frames.append(img)
        time.sleep(interval)

    if not frames:
        return None, 'No frames captured'

    filename = datetime.now().strftime('gif_%Y%m%d_%H%M%S.gif')
    filepath = os.path.join(MEDIA_DIR, filename)
    frames[0].save(
        filepath,
        save_all=True,
        append_images=frames[1:],
        loop=0,
        duration=int(1000 / fps),
        optimize=False,
    )
    app.logger.info('GIF saved: %s', filename)
    nas.enqueue(filename)
    return filename, None


# --- Routes ---

def mjpeg_generator():
    while True:
        frame = cam.read()
        if frame is not None:
            ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n'
                       + buf.tobytes() + b'\r\n')
        time.sleep(0.05)


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/stream')
def stream():
    return Response(mjpeg_generator(),
                    mimetype='multipart/x-mixed-replace; boundary=frame')


@app.route('/capture/photo', methods=['POST'])
def capture_photo():
    filename, err = save_photo()
    if err:
        return jsonify({'error': err}), 500
    return jsonify({'filename': filename, 'url': f'/static/media/{filename}', 'type': 'photo'})


@app.route('/capture/gif', methods=['POST'])
def capture_gif():
    duration = int(request.json.get('duration', 3)) if request.is_json else 3
    filename, err = save_gif(duration=duration)
    if err:
        return jsonify({'error': err}), 500
    return jsonify({'filename': filename, 'url': f'/static/media/{filename}', 'type': 'gif'})


@app.route('/media')
def list_media():
    files = []
    for f in sorted(os.listdir(MEDIA_DIR), reverse=True)[:50]:
        if not f.endswith(('.jpg', '.gif')):
            continue
        stat = os.stat(os.path.join(MEDIA_DIR, f))
        files.append({
            'filename': f,
            'url': f'/static/media/{f}',
            'type': 'gif' if f.endswith('.gif') else 'photo',
            'created': datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
            'size': stat.st_size,
            'on_nas': f in nas.uploaded,
        })
    return jsonify(files)


@app.route('/nas')
def nas_status():
    return jsonify(nas.status())


@app.route('/media/<filename>', methods=['DELETE'])
def delete_media(filename):
    # Sanitize: only allow safe filenames
    if '/' in filename or '..' in filename:
        return jsonify({'error': 'Invalid filename'}), 400
    filepath = os.path.join(MEDIA_DIR, filename)
    if not os.path.exists(filepath):
        return jsonify({'error': 'Not found'}), 404
    os.remove(filepath)
    return jsonify({'ok': True})


# --- Scheduler ---

def scheduled_gif_job():
    app.logger.info('Scheduled GIF capture starting...')
    save_gif(duration=3, fps=8)


scheduler = BackgroundScheduler(daemon=True)
scheduler.add_job(scheduled_gif_job, 'interval', hours=1, id='auto_gif',
                  next_run_time=None)  # won't fire on startup
scheduler.start()


@app.route('/schedule', methods=['GET'])
def get_schedule():
    job = scheduler.get_job('auto_gif')
    return jsonify({
        'enabled': job is not None and job.next_run_time is not None,
        'interval_hours': 1,
        'next_run': job.next_run_time.strftime('%Y-%m-%d %H:%M:%S') if job and job.next_run_time else None,
    })


@app.route('/schedule', methods=['POST'])
def set_schedule():
    data = request.get_json(silent=True) or {}
    enabled = data.get('enabled', True)
    hours = max(1, int(data.get('interval_hours', 1)))

    scheduler.remove_job('auto_gif')
    if enabled:
        scheduler.add_job(scheduled_gif_job, 'interval', hours=hours, id='auto_gif')
        next_run = scheduler.get_job('auto_gif').next_run_time
        return jsonify({'enabled': True, 'interval_hours': hours,
                        'next_run': next_run.strftime('%Y-%m-%d %H:%M:%S')})
    else:
        scheduler.add_job(scheduled_gif_job, 'interval', hours=hours, id='auto_gif',
                          next_run_time=None)
        return jsonify({'enabled': False, 'interval_hours': hours, 'next_run': None})


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, threaded=True)
