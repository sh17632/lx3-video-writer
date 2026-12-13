#!/usr/bin/env python3
"""Core pipeline: turn any video into a Panasonic DMC-LX3 style .MOV + .JPG pair.

Format facts (all measured from real LX3 files):
  * container: mdat first (8-byte header + 504 zero bytes), then chunks of
    [16000 B PCM] + [12 MJPEG frames], then moov at the end;
  * video track: 'jpeg' sample entry, vendor 'pana', 1280x720, timescale 24,
    one frame per tick, 12 frames per chunk;
  * audio track: 'twos' 16 kHz 16-bit big-endian mono, 16000 B per 0.5 s chunk;
  * the album thumbnail lives in the paired .JPG's Exif IFD1 and **must be
    4:2:2** -- the camera renders 4:2:0 / 4:4:4 thumbnails black.

Nothing here touches the camera; it only writes new files into DCIM\\*_PANA.
"""
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
FPS = 24
W, H = 1280, 720
AUDIO_RATE = 16000
FRAMES_PER_CHUNK = 12

CONTAINERS = {b'moov', b'trak', b'mdia', b'minf', b'stbl', b'edts', b'dinf', b'udta'}
BASE = 6          # TIFF header starts after b'Exif\0\0'


# --------------------------------------------------------------------- ffmpeg
def ffmpeg_exe():
    env = os.environ.get('LX3_FFMPEG')
    if env and os.path.exists(env):
        return env
    local = os.path.join(APP_DIR, 'ffmpeg.exe')
    if os.path.exists(local):
        return local
    bundled = os.path.join(getattr(sys, '_MEIPASS', APP_DIR), 'ffmpeg.exe')
    if os.path.exists(bundled):
        return bundled
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    found = shutil.which('ffmpeg')
    if found:
        return found
    raise RuntimeError('找不到 ffmpeg.exe：把它放到程序目录，或 pip install imageio-ffmpeg')


def _run(cmd, log_path):
    with open(log_path, 'wb') as log:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log,
                             stdin=subprocess.DEVNULL)
        return p


def probe(path, workdir):
    """duration / size / audio presence, parsed from ffmpeg's banner."""
    log = os.path.join(workdir, 'probe.log')
    p = _run([ffmpeg_exe(), '-hide_banner', '-i', path], log)
    p.communicate()
    text = open(log, 'rb').read().decode('utf-8', 'replace')
    dur = 0.0
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    audio = bool(re.search(r'Stream #\d+:\d+.*Audio:', text))
    size = None
    m = re.search(r'Video:.*?(\d{2,5})x(\d{2,5})', text)
    if m:
        size = (int(m.group(1)), int(m.group(2)))
    return {'duration': dur, 'size': size, 'audio': audio}


# ------------------------------------------------------------------- box glue
def parse_boxes(data, start=0, end=None):
    if end is None:
        end = len(data)
    boxes, pos = [], start
    while pos + 8 <= end:
        size = struct.unpack('>I', data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        hdr = 8
        if size == 1:
            size = struct.unpack('>Q', data[pos + 8:pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            raise ValueError(f'bad box {typ!r} size={size} at {pos}')
        box = {'type': typ, 'payload': data[pos + hdr:pos + size]}
        if typ in CONTAINERS:
            box['payload'] = None
            box['children'] = parse_boxes(data, pos + hdr, pos + size)
        boxes.append(box)
        pos += size
    return boxes


def serialize(boxes):
    out = []
    for box in boxes:
        payload = serialize(box['children']) if box.get('children') is not None else box['payload']
        out.append(struct.pack('>I', len(payload) + 8) + box['type'] + payload)
    return b''.join(out)


def child(boxes, typ):
    for box in boxes:
        if box['type'] == typ:
            return box
    raise KeyError(typ)


def _patch_v0(payload, timescale=None, duration=None):
    p = bytearray(payload)
    if p[0] != 0:
        raise ValueError('unsupported box version')
    if timescale is not None:
        p[12:16] = struct.pack('>I', timescale)
    if duration is not None:
        p[16:20] = struct.pack('>I', duration)
    return bytes(p)


def _patch_tkhd(payload, duration):
    p = bytearray(payload)
    p[20:24] = struct.pack('>I', duration)
    return bytes(p)


def _stts(entries):
    return struct.pack('>II', 0, len(entries)) + b''.join(struct.pack('>II', *e) for e in entries)


def _stsc(entries):
    return struct.pack('>II', 0, len(entries)) + b''.join(struct.pack('>III', *e) for e in entries)


def _stsz_sizes(sizes):
    return struct.pack('>III', 0, 0, len(sizes)) + b''.join(struct.pack('>I', s) for s in sizes)


def _stsz_const(count):
    return struct.pack('>III', 0, 1, count)


def _stco(offsets):
    return struct.pack('>II', 0, len(offsets)) + b''.join(struct.pack('>I', o) for o in offsets)


def load_moov(mov_path):
    """Return the moov box of a camera MOV (reads only the tail when possible)."""
    size = os.path.getsize(mov_path)
    tail = min(size, 4 << 20)
    with open(mov_path, 'rb') as fh:
        fh.seek(size - tail)
        data = fh.read(tail)
    off = data.rfind(b'moov') - 4
    if off >= 0 and off + 8 <= len(data):
        box_size = struct.unpack('>I', data[off:off + 4])[0]
        if off + box_size <= len(data):
            return data[off:off + box_size]
    data = open(mov_path, 'rb').read()
    off = data.find(b'moov') - 4
    if off < 0:
        raise ValueError('template has no moov')
    box_size = struct.unpack('>I', data[off:off + 4])[0]
    return data[off:off + box_size]


def build_mov(template_mov, frames, pcm, out_path, fps=FPS, size=(W, H)):
    n = len(frames)
    moov = [b for b in parse_boxes(load_moov(template_mov)) if b['type'] == b'moov'][0]
    traks = [t for t in moov['children'] if t['type'] == b'trak']
    video_trak, audio_trak = traks[0], traks[1]

    chunks = [frames[i:i + FRAMES_PER_CHUNK] for i in range(0, n, FRAMES_PER_CHUNK)]
    total_samples = int(round(n / fps * AUDIO_RATE))
    pcm = pcm[:total_samples * 2].ljust(total_samples * 2, b'\x00')

    per_chunk, acc = [], 0
    for i, ch in enumerate(chunks):
        if i == len(chunks) - 1:
            s = total_samples - acc
        else:
            s = int(round(len(ch) / fps * AUDIO_RATE))
            acc += s
        per_chunk.append(s)

    mdat_parts = [b'\x00' * 504]
    pos, cursor = 512, 0
    video_offsets, audio_offsets = [], []
    for ch, s in zip(chunks, per_chunk):
        audio_offsets.append(pos)
        mdat_parts.append(pcm[cursor:cursor + s * 2])
        pos += s * 2
        cursor += s * 2
        video_offsets.append(pos)
        for f in ch:
            mdat_parts.append(f)
            pos += len(f)
    mdat_payload = b''.join(mdat_parts)

    def stbl_of(trak):
        return child(child(child(trak['children'], b'mdia')['children'], b'minf')['children'], b'stbl')['children']

    v_stbl = stbl_of(video_trak)
    if tuple(size) != (W, H):
        # advertise the real frame size in stsd + tkhd (camera may or may not care)
        stsd = child(v_stbl, b'stsd')
        p = bytearray(stsd['payload'])
        p[8 + 32:8 + 34] = struct.pack('>H', size[0])
        p[8 + 34:8 + 36] = struct.pack('>H', size[1])
        stsd['payload'] = bytes(p)
        tkhd = child(video_trak['children'], b'tkhd')
        q = bytearray(tkhd['payload'])
        q[76:80] = struct.pack('>I', size[0] << 16)
        q[80:84] = struct.pack('>I', size[1] << 16)
        tkhd['payload'] = bytes(q)
    child(video_trak['children'], b'tkhd')['payload'] = _patch_tkhd(
        child(video_trak['children'], b'tkhd')['payload'], n)
    v_mdia = child(video_trak['children'], b'mdia')['children']
    child(v_mdia, b'mdhd')['payload'] = _patch_v0(child(v_mdia, b'mdhd')['payload'], fps, n)
    child(v_stbl, b'stts')['payload'] = _stts([(n, 1)])
    if len(chunks) > 1 and len(chunks[-1]) != FRAMES_PER_CHUNK:
        child(v_stbl, b'stsc')['payload'] = _stsc([(1, FRAMES_PER_CHUNK, 1),
                                                   (len(chunks), len(chunks[-1]), 1)])
    else:
        child(v_stbl, b'stsc')['payload'] = _stsc([(1, FRAMES_PER_CHUNK, 1)])
    child(v_stbl, b'stsz')['payload'] = _stsz_sizes([len(f) for f in frames])
    child(v_stbl, b'stco')['payload'] = _stco(video_offsets)

    a_stbl = stbl_of(audio_trak)
    child(audio_trak['children'], b'tkhd')['payload'] = _patch_tkhd(
        child(audio_trak['children'], b'tkhd')['payload'], total_samples)
    a_mdia = child(audio_trak['children'], b'mdia')['children']
    child(a_mdia, b'mdhd')['payload'] = _patch_v0(child(a_mdia, b'mdhd')['payload'],
                                                   AUDIO_RATE, total_samples)
    child(a_stbl, b'stts')['payload'] = _stts([(total_samples, 1)])
    if all(s == per_chunk[0] for s in per_chunk):
        a_stsc = [(1, per_chunk[0], 1)]
    else:
        a_stsc = [(1, per_chunk[0], 1), (len(chunks), per_chunk[-1], 1)]
    child(a_stbl, b'stsc')['payload'] = _stsc(a_stsc)
    child(a_stbl, b'stsz')['payload'] = _stsz_const(total_samples)
    child(a_stbl, b'stco')['payload'] = _stco(audio_offsets)

    child(moov['children'], b'mvhd')['payload'] = _patch_v0(
        child(moov['children'], b'mvhd')['payload'], fps, n)

    mdat = struct.pack('>I', len(mdat_payload) + 8) + b'mdat' + mdat_payload
    with open(out_path, 'wb') as fh:
        fh.write(mdat)
        fh.write(serialize([moov]))
    return {'frames': n, 'bytes': len(mdat) + len(serialize([moov]))}


# ---------------------------------------------------------------- poster JPG
def _jpeg_segments(data):
    assert data[:2] == b'\xff\xd8'
    app1, i = [], 2
    while i < len(data) - 1:
        marker = data[i + 1]
        if marker == 0xDA:
            return app1, data[i:]
        length = int.from_bytes(data[i + 2:i + 4], 'big')
        if marker == 0xE1:
            app1.append(data[i:i + 2 + length])
        i += 2 + length
    raise ValueError('no SOS')


def _strip_app(data):
    assert data[:2] == b'\xff\xd8'
    out, i = bytearray(b'\xff\xd8'), 2
    while i < len(data) - 1:
        marker = data[i + 1]
        if marker == 0xDA:
            out += data[i:]
            return bytes(out)
        length = int.from_bytes(data[i + 2:i + 4], 'big')
        if marker not in (0xE0, 0xE1, 0xFE):
            out += data[i:i + 2 + length]
        i += 2 + length
    return bytes(out)


def _ifd(t, off):
    E = '<' if t[BASE:BASE + 2] == b'II' else '>'
    off = BASE + off
    n = struct.unpack(E + 'H', t[off:off + 2])[0]
    entries = {}
    for k in range(n):
        p = off + 2 + k * 12
        tag, typ, cnt = struct.unpack(E + 'HHI', t[p:p + 8])
        entries[tag] = (p, typ, cnt)
    nxt = struct.unpack(E + 'I', t[off + 2 + n * 12:off + 6 + n * 12])[0]
    return entries, nxt, E


def _entry_long(t, p, E):
    return struct.unpack(E + 'I', t[p + 8:p + 12])[0]


def _thumb_geometry(thumb):
    from PIL import Image
    im = Image.open(io.BytesIO(thumb)).convert('L')
    w, h = im.size
    px = im.load()

    def row_black(y):
        return all(px[x, y] < 12 for x in range(0, w, 4))

    top = 0
    while top < h // 2 and row_black(top):
        top += 1
    return w, h, max(0, min(top, h // 2 - 1))


def build_poster(template_jpg, frame_jpg, out_jpg, date_str, gain=1.0):
    from PIL import Image

    tpl = open(template_jpg, 'rb').read()
    app1, _ = _jpeg_segments(tpl)
    if not app1:
        raise ValueError('template jpg has no Exif')
    exif = bytearray(app1[0][4:])
    E = '<' if exif[BASE:BASE + 2] == b'II' else '>'
    ifd0 = struct.unpack(E + 'I', exif[BASE + 4:BASE + 8])[0]
    _, ifd1, _ = _ifd(exif, ifd0)
    entries, _, _ = _ifd(exif, ifd1)
    t_off = _entry_long(exif, entries[0x0201][0], E)
    t_len = _entry_long(exif, entries[0x0202][0], E)
    w, h, bars = _thumb_geometry(bytes(exif[BASE + t_off:BASE + t_off + t_len]))

    im = Image.open(frame_jpg).convert('RGB')
    inner = im.resize((w, h - 2 * bars), Image.LANCZOS)
    canvas = Image.new('RGB', (w, h), (0, 0, 0))
    canvas.paste(inner, (0, bars))
    if gain and gain != 1.0:
        lut = [min(255, int(round(i * gain))) for i in range(256)]
        canvas = canvas.point(lut * 3)
    buf = io.BytesIO()
    # 4:2:2 only -- the camera's thumbnail decoder blacks out 4:2:0 / 4:4:4
    canvas.save(buf, 'JPEG', quality=80, subsampling=1, optimize=False)
    thumb = _strip_app(buf.getvalue())
    if len(thumb) > t_len:
        raise ValueError(f'thumbnail {len(thumb)} B does not fit slot {t_len} B')

    exif[BASE + t_off:BASE + t_off + t_len] = thumb + b'\x00' * (t_len - len(thumb))
    p_len = entries[0x0202][0]
    exif[p_len + 8:p_len + 12] = struct.pack(E + 'I', len(thumb))

    for m in sorted({m for m in re.findall(rb'\d{4}:\d{2}:\d{2} \d{2}:\d{2}:\d{2}', bytes(exif))
                     if not m.startswith(b'9999:99:99')}):
        exif = bytearray(bytes(exif).replace(m, date_str.encode('ascii')))

    body = _strip_app(open(frame_jpg, 'rb').read())
    seg = b'\xff\xe1' + struct.pack('>H', len(exif) + 2) + bytes(exif)
    data = b'\xff\xd8' + seg + body[2:]
    open(out_jpg, 'wb').write(data)
    return len(data)


# ------------------------------------------------------------------ card glue
def find_cards():
    cards = []
    for letter in 'DEFGHIJKLMNOPQRSTUVWXYZ':
        root = f'{letter}:\\'
        if not os.path.exists(root):
            continue
        dcim = os.path.join(root, 'DCIM')
        if not os.path.isdir(dcim):
            continue
        try:
            entries = os.listdir(dcim)
        except OSError:
            continue
        for name in entries:
            folder = os.path.join(dcim, name)
            if os.path.isdir(folder) and name.upper().endswith('_PANA'):
                try:
                    n = len(os.listdir(folder))
                except OSError:
                    n = 0
                cards.append({'root': root, 'folder': folder, 'name': name, 'count': n})
    cards.sort(key=lambda c: -c['count'])
    return cards


def next_number(folder):
    nums = [0]
    for name in os.listdir(folder):
        m = re.match(r'^P1\d{2}(\d{4})\.(?:MOV|JPG|RW2)$', name, re.I)
        if m:
            nums.append(int(m.group(1)))
    return max(nums) + 1


def make_name(folder, number):
    base = os.path.basename(folder.rstrip('\\'))
    folder2 = base.split('_')[0][-2:]          # 109_PANA -> '09'
    return f'P1{folder2}{number:04d}'


def find_templates(card_folder=None):
    """Prefer a genuine pair on the card, fall back to the bundled ones."""
    if card_folder:
        try:
            names = os.listdir(card_folder)
        except OSError:
            names = []
        movs = [n for n in names if n.upper().endswith('.MOV')]
        for mov in sorted(movs):
            jpg = os.path.splitext(mov)[0] + '.JPG'
            if os.path.exists(os.path.join(card_folder, jpg)):
                try:
                    load_moov(os.path.join(card_folder, mov))
                except Exception:
                    continue
                return (os.path.join(card_folder, mov), os.path.join(card_folder, jpg))
    return (os.path.join(APP_DIR, 'templates', 'template.mov'),
            os.path.join(APP_DIR, 'templates', 'template.jpg'))


# ------------------------------------------------------------------ pipeline
# qscale 1/2 are clamped to the same tables by ffmpeg's MJPEG encoder unless
# qmin/qmax are pinned, so "极高" carries its own qmin/qmax.
QUALITY = {'极高': 1, '高': 2, '标准': 4, '压缩': 7}


def convert(video, card_folder, quality=4, progress=None, cancel=None, gain=1.0,
            keep_temp=False, fps=FPS, size=(W, H), dither=0):
    """Encode `video` and write P1xxxxxx.MOV + .JPG into `card_folder`."""
    ff = ffmpeg_exe()
    width, height = size
    work = tempfile.mkdtemp(prefix='lx3_')
    say = progress or (lambda msg, pct=None: None)
    try:
        info = probe(video, work)
        if info['duration'] <= 0:
            raise RuntimeError('无法读取视频时长（不支持的格式？）')
        say(f'源文件 {info["duration"]:.1f} 秒，{info["size"]}，音频：{"有" if info["audio"] else "无"}')

        frames_dir = os.path.join(work, 'frames')
        os.makedirs(frames_dir, exist_ok=True)
        vf = (f'scale={width}:{height}:force_original_aspect_ratio=decrease,'
              f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,fps={fps}')
        log = os.path.join(work, 'encode.log')
        vf_full = vf
        if dither:
            # fine temporal noise breaks up banding in smooth gradients
            vf_full += f',noise=alls={int(dither)}:allf=t'
        enc = [ff, '-v', 'error', '-y', '-i', video, '-vf', vf_full,
               '-c:v', 'mjpeg', '-q:v', str(quality)]
        if quality <= 1:
            enc += ['-qmin', '1', '-qmax', '1']
        enc += ['-pix_fmt', 'yuvj420p', os.path.join(frames_dir, '%05d.jpg')]
        p = _run(enc, log)
        expected = max(1, int(round(info['duration'] * fps)))
        while p.poll() is None:
            if cancel and cancel():
                p.kill()
                raise RuntimeError('已取消')
            n = len(os.listdir(frames_dir))
            say(f'编码画面 {min(n, expected)}/{expected}', min(0.85, n / expected * 0.85))
            time.sleep(0.4)
        if p.returncode != 0:
            raise RuntimeError('ffmpeg 编码失败：\n' + open(log, 'rb').read().decode('utf-8', 'replace')[-800:])

        frames = sorted(os.path.join(frames_dir, f) for f in os.listdir(frames_dir)
                        if f.lower().endswith('.jpg'))
        if not frames:
            raise RuntimeError('没有编码出任何画面')
        say(f'共 {len(frames)} 帧', 0.87)

        pcm_path = os.path.join(work, 'audio.pcm')
        if info['audio']:
            log = os.path.join(work, 'audio.log')
            q = _run([ff, '-v', 'error', '-y', '-i', video, '-vn', '-ac', '1',
                      '-ar', str(AUDIO_RATE), '-c:a', 'pcm_s16be', '-f', 's16be', pcm_path], log)
            q.communicate()
            if q.returncode != 0:
                raise RuntimeError('ffmpeg 音频转码失败')
            pcm = open(pcm_path, 'rb').read()
        else:
            pcm = b'\x00' * int(len(frames) / fps * AUDIO_RATE) * 2
        say('封装容器', 0.92)

        mov_tpl, jpg_tpl = find_templates(card_folder)
        number = next_number(card_folder)
        stem = make_name(card_folder, number)
        out_mov = os.path.join(card_folder, stem + '.MOV')
        out_jpg = os.path.join(card_folder, stem + '.JPG')

        est = sum(os.path.getsize(f) for f in frames) + len(pcm)
        free = shutil.disk_usage(card_folder).free
        if est > free * 0.9:
            raise RuntimeError(f'卡上空间不够：需要约 {est/1e6:.0f} MB，可用 {free/1e6:.0f} MB')

        build_mov(mov_tpl, [open(f, 'rb').read() for f in frames], pcm, out_mov,
                  fps=fps, size=(width, height))
        now = time.localtime()
        build_poster(jpg_tpl, frames[0], out_jpg,
                     time.strftime('%Y:%m:%d %H:%M:%S', now), gain=gain)
        for f in (out_mov, out_jpg):
            try:
                os.utime(f, None)
            except OSError:
                pass
        say('完成', 1.0)
        return {'mov': out_mov, 'jpg': out_jpg, 'frames': len(frames),
                'seconds': len(frames) / fps}
    finally:
        if not keep_temp:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='把视频写进 LX3 的 SD 卡')
    ap.add_argument('video')
    ap.add_argument('--card', help='DCIM\\xxx_PANA 目录（默认自动找）')
    ap.add_argument('--quality', default='标准', choices=list(QUALITY))
    ap.add_argument('--gain', type=float, default=1.0)
    ap.add_argument('--fps', type=int, default=FPS, help='实验用：默认 24')
    ap.add_argument('--size', default='1280x720', help='实验用：默认 1280x720')
    ap.add_argument('--dither', type=int, default=0, help='抖动强度 0-8，抑制色带')
    a = ap.parse_args()
    folder = a.card or (find_cards()[0]['folder'] if find_cards() else None)
    if not folder:
        raise SystemExit('没找到相机卡（DCIM\\*_PANA）')
    w, h = (int(x) for x in a.size.lower().split('x'))
    r = convert(a.video, folder, QUALITY[a.quality], gain=a.gain,
                fps=a.fps, size=(w, h), dither=a.dither,
                progress=lambda m, p=None: print(m))
    print(r)
