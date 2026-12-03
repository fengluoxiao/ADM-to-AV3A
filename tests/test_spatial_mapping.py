"""360RA 13-direction placement and independent AC-4 metadata recovery."""
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave
from xml.etree import ElementTree as ET

import numpy as np
from av3s import ac4
from av3s.coordinates import scene_for_codec, sphere_to_adm
from av3s.pipeline import convert, inspect
from av3s.scene import Point, Scene
from av3s.waveio import Wave

ROOT = Path(__file__).resolve().parents[1]
# Source OAM directions, not a target bed channel order.
DIRECTIONS = [(a, 0) for a in (30, -30, 0, 109.5, -109.5)] + [
    (a, 30) for a in (30, -30, 0, 109.5, -109.5)] + [(a, -21) for a in (30, -30, 0)]


def sphere(az, el):
    az, el = math.radians(az), math.radians(el)
    return dict(x=-math.cos(el) * math.sin(az), y=math.cos(el) * math.cos(az), z=math.sin(el), gain=1)


class SpatialMappingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wav = self.root / '13.wav'
        self.meta = self.root / '13.scene.jsonl'
        t = np.arange(14400) / 48000
        pcm = np.stack([.02 * np.sin(2 * np.pi * (300 + 73 * i) * t) for i in range(13)], axis=1)
        with wave.open(str(self.wav), 'wb') as f:
            f.setparams((13, 2, 48000, 0, 'NONE', 'not compressed'))
            f.writeframes((pcm * 32768).astype('<i2').tobytes())
        self.meta.write_text(json.dumps(dict(sample=0, coordinate_system='mpeg_h_unit_sphere',
            objects=[dict(index=i, name=f'direction {i}', **sphere(a, e)) for i, (a, e) in enumerate(DIRECTIONS)])), encoding='utf-8')

    def test_ac4_maps_reference_speakers_to_room_and_keeps_lower_sign(self):
        _, scene, info = inspect(self.wav, self.meta, codec='ac4')
        points = scene.at(0)
        self.assertEqual((scene.channels, scene.objects, scene.bed, scene.lfe), (13, 13, {}, None))
        np.testing.assert_allclose([[p.x, p.y, p.z] for p in points[:3]], [[-1, 1, 0], [1, 1, 0], [0, 1, 0]], atol=1e-12)
        np.testing.assert_allclose([[p.x, p.y, p.z] for p in points[5:8]], [[-1, 1, 1], [1, 1, 1], [0, 1, 1]], atol=1e-12)
        self.assertTrue(all(p.z < 0 for p in points[10:]))
        self.assertTrue(all(p.y < -.98 for p in (points[3], points[4], points[8], points[9])))
        self.assertEqual(info['spatial_mapping']['negative_height'], 'preserve signed Z')
        self.assertIs(scene_for_codec(scene, 'ac4'), scene)  # no second room conversion
        np.testing.assert_allclose(ac4.properties(points[5])['position'], [0, 0, 1], atol=1e-12)

    def test_vivid_keeps_spherical_direction_for_all_thirteen_signals(self):
        _, scene, info = inspect(self.wav, self.meta)
        points = scene.at(0)
        self.assertEqual((scene.channels, scene.objects, scene.bed), (13, 13, {}))
        for point, (az, el) in zip(points, DIRECTIONS):
            self.assertAlmostEqual(math.degrees(math.atan2(-point.x, point.y)), az)
            self.assertAlmostEqual(math.degrees(math.asin(point.z)), el)
            self.assertAlmostEqual(math.hypot(point.x, point.y, point.z), 1)
        self.assertEqual(info['spatial_mapping']['target_coordinate_system'], 'avs3_cartesian_sphere')
        self.assertEqual(info['spatial_mapping']['negative_height'], 'preserve signed Z')

    def test_dynamic_room_mapping_preserves_timing_gain_size_and_origin(self):
        a, b = Point(**sphere(30, 30)), Point(**sphere(-30, -30))
        source = Scene([0, 800], [[a], [b]], None, ['moving'], 'test', coordinate_system='mpeg_h_unit_sphere')
        mapped = scene_for_codec(source, 'ac4')
        self.assertEqual(mapped.times, [0, 800])
        self.assertLess(mapped.at(799)[0].x, 0)
        self.assertGreater(mapped.at(800)[0].x, 0)
        self.assertLess(mapped.at(800)[0].z, 0)
        self.assertEqual(mapped.at(800)[0].gain, b.gain)
        self.assertEqual(mapped.at(800)[0].size, b.size)
        self.assertEqual(sphere_to_adm(Point()), Point())
        # Source gain evaluation remains intact for evaluator-based scenes.
        source.evaluator = lambda sample: [a if sample < 800 else b]
        evaluated = scene_for_codec(source, 'ac4')
        self.assertEqual(evaluated.at(800), mapped.at(800))

    def test_native_thirteen_signal_outputs_and_independent_ac4_positions(self):
        decoder = ROOT / '.tools/macinac4/macinac4-v0.1.0-x86_64-pc-windows-msvc/macinac4.exe'
        if not decoder.is_file() or not (ROOT / '.tools/bin/avs3Encoder.exe').is_file():
            self.skipTest('Native verification tools unavailable')
        ac4.encoder_path()
        for codec in ('ac4', 'av3a'):
            folder = self.root / codec
            output = folder / ('out.mp4' if codec == 'ac4' else 'out.m4a')
            report = convert(self.wav, output, self.meta, codec=codec)
            self.assertEqual((report['encoded_objects'], report['bed_channels_preserved']), (13, 0))
            self.assertEqual(report['validation']['crc_failures'], 0)
            self.assertEqual(list(folder.iterdir()), [output])
        adm = self.root / 'decoded.wav'
        result = subprocess.run([str(decoder), 'export-full-adm-bwf', str(self.root / 'ac4/out.mp4'), '--output', str(adm)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        audio = Wave.open(adm)
        # The ADM exporter prepends its structural 7.1.2 bed. Those ten
        # silent tracks are not additional signals in the encoded AC-4.
        self.assertEqual((audio.channels, audio.samples), (23, 14400))
        pcm = audio.read(0, audio.samples)
        self.assertEqual(float(np.abs(pcm[:, :10]).max()), 0)
        self.assertTrue(np.all(np.abs(pcm[:, 10:]).max(axis=0) > 0))
        xml = ET.fromstring(audio.chunks[b'axml'].rstrip(b'\0'))
        channels = [n for n in xml.iter() if n.tag.split('}')[-1] == 'audioChannelFormat'
                    and n.get('typeDefinition') == 'Objects']
        self.assertEqual(len(channels), 13)
        expected = inspect(self.wav, self.meta, codec='ac4')[1].at(0)
        for channel, point in zip(channels, expected):
            block = next(n for n in channel if n.tag.split('}')[-1] == 'audioBlockFormat')
            pos = {n.get('coordinate'): float(n.text) for n in block if n.tag.split('}')[-1] == 'position'}
            np.testing.assert_allclose([pos['X'], pos['Y'], pos['Z']], [point.x, point.y, point.z], atol=1/15 + 1e-6)


if __name__ == '__main__':
    unittest.main()
