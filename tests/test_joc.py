"""Real application conversion and suffix-independent EC-3 containers."""
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import wave

import numpy as np
from av3s import joc, inputs, mpegh
from av3s.coordinates import adm_cartesian
from av3s.mp4 import atoms, box, full, copy_tags
from av3s.pipeline import convert, Cancelled
from av3s.waveio import Wave

ROOT = Path(__file__).resolve().parents[1]


class JocTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wav = self.root / '母版.wav'
        t = np.arange(12345) / 48000
        pcm = np.stack([np.sin(t * 2 * np.pi * 430), np.cos(t * 2 * np.pi * 610)], axis=1) * .03
        with wave.open(str(self.wav), 'wb') as f:
            f.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            f.writeframes((pcm * 32768).astype('<i2').tobytes())
        self.scene = self.root / 'scene.jsonl'
        self.scene.write_text(json.dumps(dict(sample=0, objects=[dict(x=-1, y=1, z=1, name='Left "quoted"'), dict(x=1, y=1, z=-.5)])), encoding='utf-8')

    def native(self):
        try:
            return joc.encoder_path()
        except ValueError:
            self.skipTest('JOCForge 1.2.0 component unavailable')

    def test_reference_speaker_directions_map_to_adm_room(self):
        for az, el, xyz in [(0, 0, (0, 1, 0)), (30, 0, (-1, 1, 0)),
                            (-30, 0, (1, 1, 0)), (110, 30, (-1, -1, 1)),
                            (-110, 30, (1, -1, 1)), (180, 0, (0, -1, 0)),
                            (0, 90, (0, 0, 1)), (0, -90, (0, 0, -1))]:
            np.testing.assert_allclose(adm_cartesian(az, el), xyz, atol=1e-12)
        self.assertLess(adm_cartesian(0, -21)[2], 0)
        with self.assertRaises(ValueError):
            adm_cartesian(0, 0, math.inf)

    def test_program_m4a_and_mp4_are_byte_identical_and_keep_tags(self):
        self.native()
        tags = self.root / 'tags.mp4'
        udta = box(b'udta', full(b'meta', box(b'ilst', box(b'\xa9nam', box(b'data', struct.pack('>II', 1, 0) + '歌曲'.encode())))))
        tags.write_bytes(box(b'ftyp', b'isom' + bytes(4)) + box(b'moov', udta))
        outputs = [self.root / ('result' + suffix) for suffix in ('.m4a', '.mp4')]
        reports = []
        # Distinct stems avoid report/backup collisions between independent jobs.
        outputs[1] = self.root / 'other.mp4'
        for output in outputs:
            reports.append(convert(self.wav, output, self.scene, codec='eac3', tags=tags))
        self.assertEqual(outputs[0].read_bytes(), outputs[1].read_bytes())
        self.assertEqual(copy_tags(outputs[0]), udta)
        report = reports[0]
        self.assertEqual(report['output_samples'], 12345)
        self.assertEqual(report['encoded_objects'], 15)
        self.assertEqual(report['validation']['frames'], math.ceil((12345 + 256) / 1536))
        self.assertEqual(report['validation']['crc_failures'], 0)
        self.assertEqual(report['validation']['container_brand'], 'isom')
        self.assertEqual(report['validation']['dec3'], '1800200f000110')
        self.assertEqual(report['joc_mapping']['lower_hemisphere_sources'], [1])
        movie = outputs[0].read_bytes()
        def entries(start, end):
            for kind, _, begin, stop in atoms(movie, start, end):
                if kind in (b'moov', b'trak', b'mdia', b'minf', b'stbl'):
                    yield from entries(begin, stop)
                elif kind == b'stsd':
                    yield next(atoms(movie, begin + 8, stop))
        entry = next(entries(0, len(movie)))
        self.assertEqual(entry[0], b'ec-3')
        self.assertEqual(struct.unpack_from('>H', movie, entry[2] + 16)[0], 6)
        self.assertEqual(movie[8:28], b'isom\0\0\0\0isomiso2mp41')
        decoder = ROOT / '.tools/cavern-export/CavernExport.exe'
        if decoder.is_file():
            decoded = self.root / 'decoded.wav'
            result = subprocess.run([str(decoder), 'export', str(outputs[0]), str(decoded), '256', '12345'],
                                    capture_output=True, text=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            audio = Wave.open(decoded)
            self.assertEqual((audio.samples, audio.channels), (12345, 16))
            pcm = audio.read(0, audio.samples)
            self.assertTrue(np.isfinite(pcm).all())
            self.assertGreater(float(np.abs(pcm).max()), .001)
        data = outputs[0].read_bytes()
        mdat = next(a for a in atoms(data) if a[0] == b'mdat')
        stream = self.root / 'corrupt.ec3'
        raw = bytearray(data[mdat[2]:mdat[3]])
        raw[30] ^= 1
        stream.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, 'CRC'):
            joc.validate_stream(stream, report['validation']['frames'], lambda: None)

    def test_cancelled_job_does_not_publish_and_existing_output_is_safe(self):
        self.native()
        flag = self.root / 'cancel'
        output = self.root / 'cancelled.mp4'
        def events(**event):
            if event.get('phase') == 'encode':
                flag.touch()
        with self.assertRaises(Cancelled):
            convert(self.wav, output, self.scene, codec='eac3', cancel_file=flag, emit=events)
        self.assertFalse(list(self.root.glob('cancelled.*')))
        output.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, '已存在'):
            convert(self.wav, output, self.scene, codec='eac3')
        self.assertEqual(output.read_bytes(), b'keep')

    def test_360ra_real_import_uses_bs2127_and_keeps_original_oam(self):
        self.native()
        try:
            mpegh.decoder_path()
        except ValueError:
            self.skipTest('MPEG-H component unavailable')
        source = ROOT / 'tests/fixtures/mpegh/below4-sce.mhas'
        output = self.root / '360ra.mp4'
        report = inputs.convert_input(source, output, codec='eac3', duration=.05, keep_sidecars=True)
        self.assertEqual(report['joc_mapping']['source_coordinate_system'], 'mpeg_h_unit_sphere')
        self.assertEqual(report['joc_mapping']['coordinate_conversion'], 'ITU-R BS.2127-0 section 10')
        self.assertTrue(report['joc_mapping']['lower_hemisphere_sources'])
        original = json.loads(output.with_suffix('.source.scene.jsonl').read_text(encoding='utf-8').splitlines()[0])
        self.assertEqual(original['coordinate_system'], 'mpeg_h_unit_sphere')
        self.assertLess(original['objects'][0]['z'], 0)
        self.assertTrue(output.with_suffix('.source.mpegh.oam.bs').is_file())
        clean_folder = self.root / 'audio-only'
        clean_output = clean_folder / '360ra.mp4'
        inputs.convert_input(source, clean_output, codec='eac3', duration=.05)
        self.assertEqual(list(clean_folder.iterdir()), [clean_output])

    def test_bad_bitrate_is_rejected_before_encoding(self):
        with self.assertRaisesRegex(ValueError, '码率'):
            convert(self.wav, self.root / 'bad.mp4', self.scene, codec='eac3', bitrate=1500)

    def test_legacy_mpegh_export_receipt_recovers_coordinate_type(self):
        from av3s.scene import load_scene
        self.wav.with_suffix('.export.json').write_text(json.dumps(dict(importer='mpegh', samples=12345,
            source=dict(decoder='Ittiam/libmpegh', channels=2))), encoding='utf-8')
        self.assertEqual(load_scene(Wave.open(self.wav), self.scene).coordinate_system, 'mpeg_h_unit_sphere')
        value = json.loads(self.scene.read_text(encoding='utf-8'))
        value['coordinate_system'] = 'adm'
        self.scene.write_text(json.dumps(value), encoding='utf-8')
        self.assertEqual(load_scene(Wave.open(self.wav), self.scene).coordinate_system, 'adm')

    def test_polar_adm_is_converted_for_joc_without_changing_vivid_mapping(self):
        from av3s.scene import load_scene
        xml = ['<audioFormatExtended>']
        chna = bytearray(struct.pack('<HH', 2, 2))
        for i in range(2):
            uid, channel = f'ATU_{i + 1:08X}', f'AC_0003{4097 + i:04X}'
            chna.extend(struct.pack('<H12s14s11sB', i + 1, uid.encode(), channel.encode(), b'', 0))
            xml.append(f'<audioTrackUID UID="{uid}"><audioChannelFormatIDRef>{channel}</audioChannelFormatIDRef></audioTrackUID><audioChannelFormat audioChannelFormatID="{channel}" typeLabel="0003"><audioBlockFormat><position coordinate="azimuth">30</position><position coordinate="elevation">30</position></audioBlockFormat></audioChannelFormat>')
        xml.append('</audioFormatExtended>')
        def chunk(kind, content):
            return struct.pack('<4sI', kind, len(content)) + content + (b'\0' if len(content) & 1 else b'')
        raw = self.wav.read_bytes() + chunk(b'axml', ''.join(xml).encode()) + chunk(b'chna', chna)
        raw = raw[:4] + struct.pack('<I', len(raw) - 8) + raw[8:]
        self.wav.write_bytes(raw)
        audio = Wave.open(self.wav)
        converted = load_scene(audio, adm_room=True).at(0)[0]
        np.testing.assert_allclose([converted.x, converted.y, converted.z], [-1, 1, 1], atol=1e-12)
        from av3s.pipeline import inspect
        ac4_point = inspect(self.wav, codec='ac4')[1].at(0)[0]
        np.testing.assert_allclose([ac4_point.x, ac4_point.y, ac4_point.z], [-1, 1, 1], atol=1e-12)
        legacy = load_scene(audio).at(0)[0]
        self.assertAlmostEqual(legacy.z, .5)

    def test_zero_duration_edit_uses_correlated_media_and_pcm_end(self):
        from av3s.cavern import presentation
        try:
            mpegh.decoder_path()
        except ValueError:
            self.skipTest('MPEG-H component unavailable')
        data = bytearray((ROOT / 'tests/fixtures/mpegh/moving4-mha1.mp4').read_bytes())
        def walk(start, end):
            for kind, _, begin, stop in atoms(data, start, end):
                if kind in (b'moov', b'trak', b'mdia', b'minf', b'stbl', b'edts'):
                    yield from walk(begin, stop)
                else:
                    yield kind, begin, stop
        boxes = {k: (a, b) for k, a, b in walk(0, len(data))}
        start = boxes[b'elst'][0]
        self.assertEqual(data[start], 0)
        struct.pack_into('>I', data, start + 8, 0)
        path = self.root / 'zero-edit.mp4'
        path.write_bytes(data)
        info = inputs.inspect_input(path, codec='eac3')
        self.assertTrue(info['presentation']['zero_duration_edit_recovered'])
        self.assertEqual(info['presentation']['media_start_samples'], 1600)
        self.assertEqual(info['samples'], 14784)
        # A declared duration alone cannot justify recovery when it disagrees
        # with either the sample table or the independently decoded PCM.
        media = boxes[b'mdhd'][0]
        struct.pack_into('>I', data, media + 16, 16385)
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, '有效区间'):
            presentation(path, 16384, (b'mha1',))


if __name__ == '__main__':
    unittest.main()
