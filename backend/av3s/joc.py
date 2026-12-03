"""Native JOCForge 1.2.0 conversion, using the shared ISO BMFF muxer."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import time
from xml.sax.saxutils import escape

import numpy as np
from .ac4 import crc16, BED_POSITIONS
from .mp4 import Bits, mux

CAPACITY = 128
RATES = (384, 448, 576, 640, 768, 1024)
DELAY = 256
FRAME = 1536
OBJECTS = 15
VERSION = '1.2.0'


def encoder_path(override=None):
    root = Path(__file__).resolve().parents[2]
    candidates = [Path(override)] if override else [Path(os.environ['AV3S_JOC_ENCODER'])] if os.environ.get('AV3S_JOC_ENCODER') else [
        root / 'tools/jocforge/jocforge.exe', root / '.tools/jocforge-bin/jocforge.exe',
        root / '.tools/jocforge-v1.2.0/jocforge.exe']
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise ValueError('找不到 JOCForge 编码组件，请运行 scripts/setup-jocforge.ps1 或使用完整便携包。')


def _chunk(kind, data):
    return struct.pack('<4sI', kind, len(data)) + data + (b'\0' if len(data) & 1 else b'')


def _time(sample):
    # ADM time precision in the source parser is five decimals.
    ticks = round(sample * 100000 / 48000)
    whole, fraction = divmod(ticks, 100000)
    hours, seconds = divmod(whole, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}.{fraction:05}'


def prepare_adm(wave, scene, read_pcm, first, samples, work, check, emit):
    sources = [i for i in range(scene.channels) if i != scene.lfe]
    if not sources:
        raise ValueError('E-AC-3 JOC 需要至少一路非 LFE 音频。')
    total, channels = samples + DELAY, 10 + len(sources)
    states = [[] for _ in sources]
    lower = set()
    for sample in range(0, samples, FRAME):
        check()
        points = scene.at(first + sample)
        for j, i in enumerate(sources):
            point = points[i]
            if i in scene.bed:
                label = scene.bed[i]
                if label not in BED_POSITIONS:
                    raise ValueError(f'E-AC-3 JOC 不支持声床角色 {label}。')
                xyz = BED_POSITIONS[label]
            else:
                xyz = (point.x, point.y, point.z)
                if scene.coordinate_system == 'mpeg_h_unit_sphere':
                    from .coordinates import adm_cartesian
                    radius = min(1., math.sqrt(sum(p * p for p in xyz)))
                    azimuth = math.degrees(math.atan2(-point.x, point.y))
                    elevation = math.degrees(math.asin(max(-1., min(1., point.z / radius)))) if radius else 0.
                    xyz = adm_cartesian(azimuth, elevation, radius)
            if xyz[2] < 0:
                lower.add(i)
            position = (xyz[0], xyz[1], max(0., xyz[2]))
            if not states[j] or states[j][-1][1] != position:
                states[j].append((sample, position))
    duration = _time(total)
    formats, references = [], []
    chna = bytearray(struct.pack('<HH', channels, channels))
    bed = ('L', 'R', 'C', 'LFE', 'Ls', 'Rs', 'Lrs', 'Rrs', 'Ltm', 'Rtm')
    for row in range(channels):
        direct = row < 10
        kind, j = (1, row) if direct else (3, row - 10)
        typ = 'DirectSpeakers' if direct else 'Objects'
        uid = f'ATU_{row + 1:08X}'
        ident = f'{kind:04X}{4097 + j:04X}'
        ac, at, stream = 'AC_' + ident, 'AT_' + ident + '_01', 'AS_' + ident
        pack = f'AP_{kind:04X}{4097 if direct else 4097 + j:04X}'
        name = bed[j] if direct else escape(scene.names[sources[j]], {'"': '&quot;', "'": '&apos;'})
        blocks = []
        values = [(0, (0., 1., 0.))] if direct else states[j]
        for index, (sample, xyz) in enumerate(values):
            end = values[index + 1][0] if index + 1 < len(values) else total
            pos = ''.join(f'<position coordinate="{axis}">{value:.9f}</position>' for axis, value in zip('XYZ', xyz))
            extra = f'<speakerLabel>RC_{bed[j]}</speakerLabel>' if direct else '<jumpPosition interpolationLength="0">1</jumpPosition>'
            blocks.append(f'<audioBlockFormat audioBlockFormatID="AB_{ident}_{index + 1:08X}" rtime="{_time(sample)}" duration="{_time(end - sample)}"><cartesian>1</cartesian>{pos}{extra}</audioBlockFormat>')
        formats.append(f'<audioChannelFormat audioChannelFormatID="{ac}" typeDefinition="{typ}" typeLabel="{kind:04X}">{"".join(blocks)}</audioChannelFormat><audioStreamFormat audioStreamFormatID="{stream}" formatLabel="0001"><audioChannelFormatIDRef>{ac}</audioChannelFormatIDRef><audioTrackFormatIDRef>{at}</audioTrackFormatIDRef></audioStreamFormat><audioTrackFormat audioTrackFormatID="{at}" formatLabel="0001"><audioStreamFormatIDRef>{stream}</audioStreamFormatIDRef></audioTrackFormat><audioTrackUID UID="{uid}" sampleRate="48000" bitDepth="24"><audioTrackFormatIDRef>{at}</audioTrackFormatIDRef><audioPackFormatIDRef>{pack}</audioPackFormatIDRef></audioTrackUID>')
        chna.extend(struct.pack('<H12s14s11sB', row + 1, uid.encode(), at.encode(), pack.encode(), 0))
        if not direct:
            obj = f'AO_{4107 + j:04X}'
            references.append(obj)
            formats.append(f'<audioObject audioObjectID="{obj}" audioObjectName="{name}" start="00:00:00.00000" duration="{duration}"><audioPackFormatIDRef>{pack}</audioPackFormatIDRef><audioTrackUIDRef>{uid}</audioTrackUIDRef></audioObject><audioPackFormat audioPackFormatID="{pack}" typeDefinition="Objects" typeLabel="0003"><audioChannelFormatIDRef>{ac}</audioChannelFormatIDRef></audioPackFormat>')
    tracks = ''.join(f'<audioTrackUIDRef>ATU_{i + 1:08X}</audioTrackUIDRef>' for i in range(10))
    bed_channels = ''.join(f'<audioChannelFormatIDRef>AC_0001{4097 + i:04X}</audioChannelFormatIDRef>' for i in range(10))
    formats.append(f'<audioObject audioObjectID="AO_1001" audioObjectName="Encoder carrier bed" start="00:00:00.00000" duration="{duration}"><audioPackFormatIDRef>AP_00011001</audioPackFormatIDRef>{tracks}</audioObject><audioPackFormat audioPackFormatID="AP_00011001" typeDefinition="DirectSpeakers" typeLabel="0001">{bed_channels}</audioPackFormat>')
    refs = ''.join(f'<audioObjectIDRef>{i}</audioObjectIDRef>' for i in ['AO_1001'] + references)
    xml = f'<ebuCoreMain xmlns="urn:ebu:metadata-schema:ebuCore_2017"><coreMetadata><format><audioFormatExtended><audioProgramme audioProgrammeID="APR_1001"><audioContentIDRef>ACO_1001</audioContentIDRef></audioProgramme><audioContent audioContentID="ACO_1001">{refs}</audioContent>{"".join(formats)}</audioFormatExtended></format></coreMetadata></ebuCoreMain>'.encode()
    # Structural control data for our generated ADM, not source Dolby provenance.
    rows = bytearray(142 + 2 * channels)
    struct.pack_into('<IH', rows, 0, 0xf8726fbd, channels)
    dbmd = bytearray(4)
    for ident, data in ((9, bytes(248)), (10, rows)):
        length = struct.pack('<H', len(data))
        dbmd.extend(bytes([ident]) + length + data + bytes([(-sum(data) - length[0]) & 255]))
    dbmd.append(0)
    headers = _chunk(b'fmt ', struct.pack('<HHIIHH', 1, channels, 48000, channels * 144000, channels * 3, 24))
    headers += _chunk(b'axml', xml) + _chunk(b'chna', chna) + _chunk(b'dbmd', dbmd)
    cache = work / 'joc-source.f32'
    peak = 0.
    with cache.open('wb') as f:
        for begin in range(0, samples, 48000):
            check()
            n = min(48000, samples - begin)
            block = read_pcm(first + begin, n).astype(np.float32)
            block *= scene.pcm_gains(first + begin, n, list(range(scene.channels)))
            if not np.isfinite(block).all():
                raise ValueError('JOC 输入音频含 NaN 或无穷大。')
            peak = max(peak, float(np.abs(block).sum(axis=1).max()))
            f.write(block.astype('<f4').tobytes())
            emit(type='progress', phase='prepare', progress=round(10 * (begin + n) / samples, 1), message='JOC：准备对象音频与源增益')
    scale = min(1., .9 / max(peak, 1e-20))
    data_size = total * channels * 3
    riff_size = 4 + len(headers) + 8 + data_size + (data_size & 1)
    large = riff_size > 0xffffffff
    adm = work / 'joc-input.adm.wav'
    with adm.open('wb') as f, cache.open('rb') as original:
        if large:
            f.write(b'RF64' + struct.pack('<I', 0xffffffff) + b'WAVE')
            f.write(_chunk(b'ds64', struct.pack('<QQQI', riff_size + 36, data_size, total, 0)))
        else:
            f.write(b'RIFF' + struct.pack('<I', riff_size) + b'WAVE')
        f.write(headers + b'data' + struct.pack('<I', 0xffffffff if large else data_size))
        for begin in range(0, total, 48000):
            check()
            n = min(48000, total - begin)
            active = max(0, min(n, samples - begin))
            block = np.zeros((n, channels), dtype=np.float32)
            if active:
                pcm = np.frombuffer(original.read(active * scene.channels * 4), dtype='<f4').reshape(active, scene.channels)
                block[:active, 10:] = pcm[:, sources] * scale
                if scene.lfe is not None:
                    block[:active, 3] = pcm[:, scene.lfe] * scale
            values = np.rint(block * 8388608).astype(np.int32).reshape(-1).astype(np.uint32)
            f.write(np.stack([values & 255, (values >> 8) & 255, (values >> 16) & 255], axis=1).astype(np.uint8).tobytes())
        if data_size & 1:
            f.write(b'\0')
    return adm, dict(source_signal_channels=scene.channels, generated_adm_tracks=channels,
        generated_bed_tracks=10, source_lfe_to_bed_row=3 if scene.lfe is not None else None,
        lower_hemisphere_sources=sorted(lower), lower_direction_policy='project to horizontal; original metadata retained',
        position_sampling_samples=FRAME, position_sampling='held snapshots; additional native JOC quantization',
        source_coordinate_system=scene.coordinate_system,
        coordinate_conversion='ITU-R BS.2127-0 section 10' if scene.coordinate_system == 'mpeg_h_unit_sphere' else 'source ADM Cartesian',
        source_extent_mapping='extent not mapped', generated_dbmd='structural controls only; not source Dolby provenance',
        pcm_peak_sum_before_headroom=peak, uniform_gain=scale, uniform_gain_db=20 * math.log10(scale))


def validate_stream(path, expected, check):
    sizes, digest = [], hashlib.sha256()
    with path.open('rb') as f:
        while head := f.read(4):
            check()
            if len(head) != 4 or head[:2] != b'\x0b\x77':
                raise ValueError('E-AC-3 同步帧截断或同步字无效。')
            size = ((int.from_bytes(head[2:4], 'big') & 0x7ff) + 1) * 2
            if size < 8:
                raise ValueError('E-AC-3 帧长度无效。')
            frame = head + f.read(size - 4)
            if len(frame) != size or crc16(frame[2:]) != 0:
                raise ValueError(f'E-AC-3 第 {len(sizes)} 帧截断或 CRC 无效。')
            bits = Bits(frame[2:])
            fields = [bits.read(n) for n in (2, 3, 11, 2, 2, 3, 1, 5)]
            if fields[:2] != [0, 0] or fields[3:] != [0, 3, 7, 1, 16]:
                raise ValueError('E-AC-3 输出未满足原生 48 kHz / 5.1 六块独立流配置。')
            sizes.append(size)
            digest.update(frame)
    if len(sizes) != expected:
        raise ValueError('E-AC-3 输出帧数不符合完整音轨与编码延迟要求。')
    return sizes, dict(frames=len(sizes), crc_failures=0, elementary_sha256=digest.hexdigest())


def encode(wave, scene, read_pcm, first, samples, work, encoder, bitrate, udta, check, emit):
    if bitrate not in RATES:
        raise ValueError('E-AC-3 JOC 码率必须为 384、448、576、640、768 或 1024 kbps。')
    version = subprocess.run([str(encoder), '--version'], capture_output=True, text=True,
                             timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if version.returncode or version.stdout.strip() != 'jocforge ' + VERSION:
        raise ValueError('E-AC-3 JOC 当前要求 JOCForge 1.2.0，请更新完整便携包。')
    adm, mapping = prepare_adm(wave, scene, read_pcm, first, samples, work, check, emit)
    stream = work / 'joc.ec3'
    log_path = work / 'joc-encoder.log'
    emit(type='progress', phase='encode', progress=15, message='JOCForge：原生 5.1 E-AC-3 JOC 编码')
    with log_path.open('w+b') as log:
        args = [str(encoder), 'encode', str(adm.resolve()), str(stream.resolve()),
                '--joc-layout', 'idx3', '--joc-objects', str(OBJECTS), '--data-rate', str(bitrate)]
        proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        last = None
        try:
            while proc.poll() is None:
                check()
                log.flush()
                with log_path.open('rb') as reader:
                    reader.seek(max(0, log_path.stat().st_size - 4000))
                    tail = reader.read().decode('utf-8', 'replace')
                matches = re.findall(r'(Meter prepass|Programme callbacks).*?\s(\d+)%', tail)
                if matches:
                    stage, percent = matches[-1]
                    progress = 15 + int(percent) * (.15 if stage == 'Meter prepass' else .55) + (15 if stage == 'Programme callbacks' else 0)
                    if (stage, percent) != last:
                        emit(type='progress', phase='encode', progress=progress, message=f'JOC：{stage} {percent}%')
                        last = stage, percent
                time.sleep(.2)
            if proc.returncode or not stream.is_file():
                raise ValueError('JOCForge 编码失败：' + log_path.read_bytes()[-1800:].decode('utf-8', 'replace'))
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    check()
    emit(type='progress', phase='verify', progress=90, message='JOC：逐帧校验 CRC，统一封装 MP4 / M4A 并保留歌曲标签')
    sizes, validation = validate_stream(stream, math.ceil((samples + DELAY) / FRAME), check)
    # Single independent native 5.1 substream, plus JOC extension type A.
    dec3 = (bitrate << 3).to_bytes(2, 'big') + bytes.fromhex('200f000110')
    staged = work / 'joc-output.mp4'
    validation.update(mux(stream, staged, 6, len(sizes), samples, udta,
        eac3=dict(delay=DELAY, bitrate=bitrate * 1000, dec3=dec3, sizes=sizes)))
    from .cavern import exporter_path, run
    try:
        inspector = exporter_path()
    except ValueError:
        validation['joc_objects_verified'] = False
    else:
        check()
        inspected = run('inspect', staged, cavern=inspector)
        if inspected.get('input_codec') != 'E-AC-3 JOC' or inspected.get('objects') != OBJECTS:
            raise ValueError('E-AC-3 输出未通过独立 JOC 对象层检查。')
        validation.update(joc_objects_verified=True, actual_joc_objects=inspected['objects'])
    details = dict(encoder_source='https://github.com/chyinan/JOCForge/releases/tag/v1.2.0',
        encoder_version=VERSION, encoder_commit=None, encoder_sha256=hashlib.sha256(encoder.read_bytes()).hexdigest(),
        codec_mode='native 5.1 / idx3', coded_object_slots=OBJECTS, encoded_objects=OBJECTS,
        encoded_channels=16, objects_preserved=0, bed_channels_preserved=int(scene.lfe is not None),
        bed_layout='LFE' if scene.lfe is not None else None, bed_speakers={0: 'LFE'} if scene.lfe is not None else {},
        source_lfe_carrier=scene.lfe, lfe_carrier=0,
        pcm_bit_depth=24, pcm_gain_baked=True, metadata_delay_samples=DELAY,
        metadata_sampling='1536-sample held ADM snapshots',
        quantization='native JOCForge JOC/OAMD; source extent omitted; negative height projected to horizontal',
        audio_reconstruction_lossy=True, independent_decoder_verified=False,
        apple_native_device_verified=False, dolby_avr_verified=False, joc_mapping=mapping)
    return staged, validation, details
