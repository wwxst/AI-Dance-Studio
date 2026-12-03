"""Offline fixture and CPU renderer; no model inference."""
import json
import subprocess
from fractions import Fraction
from pathlib import Path


def run(args):
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', *args], check=True, timeout=120, capture_output=True)


def inspect(path):
    if not 0 < path.stat().st_size <= 200 * 1024 * 1024:
        raise ValueError('output size limit')
    data = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(path)], timeout=15))
    video = [s for s in data['streams'] if s['codec_type'] == 'video']
    if len(video) != 1:
        raise ValueError('expected one video stream')
    stream = video[0]
    if stream['codec_name'] != 'h264' or (stream['width'], stream['height']) != (720, 1280) or Fraction(stream['avg_frame_rate']) != 30 or stream['pix_fmt'] != 'yuv420p' or stream['sample_aspect_ratio'] != '1:1':
        raise ValueError('unexpected video format')
    frames = int(stream['nb_frames'])
    duration = Fraction(stream['duration'])
    if not 0 < frames <= 900 or abs(duration - Fraction(frames, 30)) > Fraction(1, 1000):
        raise ValueError('unexpected video duration')
    audio = [s for s in data['streams'] if s['codec_type'] == 'audio']
    if len(audio) > 1 or len(data['streams']) != 1 + len(audio):
        raise ValueError('unexpected streams')
    if audio and (audio[0]['codec_name'] != 'aac' or abs(Fraction(audio[0]['duration']) - duration) > Fraction(1, 30)):
        raise ValueError('unexpected audio format or duration')
    run(['-xerror', '-i', str(path), '-map', '0:v:0', '-map', '0:a?', '-f', 'null', '-'])
    return frames, bool(audio)


def fixture(reference, destination):
    # Static one-second mock, visibly marked by a magenta strip; not a dance.
    run(['-loop', '1', '-framerate', '30', '-i', str(reference), '-vf', 'drawbox=x=0:y=0:w=iw:h=24:color=magenta:t=fill,setsar=1', '-frames:v', '30', '-an', '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p', str(destination)])
    if inspect(destination) != (30, False):
        raise ValueError('invalid mock fixture')


def render(raw, destination, config, music=None):
    frames, _ = inspect(raw)
    # The current mock is already normalized to the target canvas. General
    # provider geometry and VFR conversion are a separate P2 requirement.
    args = ['-i', str(raw)]
    if music is None:
        args += ['-map', '0:v:0', '-c:v', 'copy', '-an']
    else:
        start = config['music_source_start_ms'] / 1000
        delay = config['music_delay_ms']
        if delay >= frames * 1000 / 30:
            raise ValueError('music delay exceeds video')
        duration = f'{frames / 30:.9f}'
        args += ['-i', str(music), '-filter_complex', f'[1:a:0]atrim=start={start},asetpts=PTS-STARTPTS,adelay={delay}:all=1,apad,atrim=duration={duration}[a]', '-map', '0:v:0', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac', '-ar', '48000']
    run([*args, '-movflags', '+faststart', str(destination)])
    if inspect(destination) != (frames, music is not None):
        raise ValueError('render validation failed')
