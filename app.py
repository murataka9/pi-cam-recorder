import cv2
import os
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

# --- Capture helpers ---

def save_photo():
    frame = cam.read()
    if frame is None:
        return None, 'Camera not ready'
    filename = datetime.now().strftime('photo_%Y%m%d_%H%M%S.jpg')
    filepath = os.path.join(MEDIA_DIR, filename)
    cv2.imwrite(filepath, frame)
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
        })
    return jsonify(files)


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
