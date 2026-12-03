"""Lossless music tags through object-WAV export and a later conversion."""
import json
from pathlib import Path
import shutil
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

from av3s import cavern
from av3s.mp4 import box, full, copy_tags
from av3s.pipeline import convert
from av3s.waveio import Wave, append_source_tags


class MusicTagTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wav = self.root / 'objects.wav'
        with wave.open(str(self.wav), 'wb') as dst:
            dst.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            dst.writeframes(struct.pack('<hh', 1200, -600) * 4800)
        self.scene = self.wav.with_suffix('.scene.jsonl')
        self.scene.write_text(json.dumps(dict(sample=0, objects=[dict(x=-.5), dict(x=.5)])))
        fields = [(b'\xa9nam', '歌名 アイドル'.encode()), (b'\xa9ART', b'YOASOBI'),
                  (b'\xa9alb', '专辑 アイドル'.encode()), (b'aART', b'YOASOBI'),
                  (b'\xa9lyr', '歌词\n第二行'.encode()), (b'covr', b'\x89PNG\r\n\x1a\ncover-fixture')]
        self.tags = box(b'udta', full(b'meta', box(b'ilst', b''.join(
            box(key, box(b'data', struct.pack('>II', 14 if key == b'covr' else 1, 0) + value))
            for key, value in fields))))
        self.meta = full(b'meta', full(b'hdlr', bytes(4) + b'mdta' + bytes(12)))
        self.source = self.root / 'source.m4a'
        self.source.write_bytes(box(b'ftyp', b'isom' + bytes(4)) + box(b'moov', self.tags + self.meta))

    def test_movie_udta_and_meta_are_both_copied(self):
        self.assertEqual(copy_tags(self.source), self.tags + self.meta)
        self.source.write_bytes(box(b'moov', self.meta))
        self.assertEqual(copy_tags(self.source), self.meta)

    def test_riff_and_rf64_keep_pcm_and_update_container_size(self):
        original = Wave.open(self.wav).read(0, 4800)
        for large in (False, True):
            path = self.root / ('large.wav' if large else 'small.wav')
            if large:
                data = self.wav.read_bytes()[44:]
                ds64 = b'ds64' + struct.pack('<IQQQI', 28, 0, len(data), 4800, 0)
                body = ds64 + self.wav.read_bytes()[12:36] + b'data' + struct.pack('<I', 0xffffffff) + data
                path.write_bytes(b'RF64' + struct.pack('<I', 0xffffffff) + b'WAVE' + body)
            else:
                shutil.copyfile(self.wav, path)
            append_source_tags(path, copy_tags(self.source))
            audio = Wave.open(path)
            self.assertEqual(audio.chunks[b'm4at'], self.tags + self.meta)
            self.assertTrue((audio.read(0, audio.samples) == original).all())
            raw = path.read_bytes()
            self.assertEqual(struct.unpack_from('<Q' if large else '<I', raw, 20 if large else 4)[0], len(raw) - 8)

    def test_cavern_export_then_vivid_restores_album_artist_cover_and_lyrics(self):
        def export_audio(command, source, output, *args):
            shutil.copyfile(self.wav, output)
            shutil.copyfile(self.scene, Path(output).with_suffix('.scene.jsonl'))
            return dict(source=dict(sparse_workaround=False))
        info = dict(samples=4800, rate=48000, presentation=dict(media_start_samples=0))
        exported = self.root / 'exported.wav'
        with patch('av3s.cavern.inspect_input', return_value=info), patch('av3s.cavern.run', side_effect=export_audio):
            report = cavern.export_input(self.source, exported)
        self.assertTrue(report['music_tags']['embedded_in_wav'])
        encoded = self.root / 'result.m4a'
        receipt = convert(exported, encoded, exported.with_suffix('.scene.jsonl'))
        self.assertEqual(copy_tags(encoded), copy_tags(self.source))
        self.assertEqual(receipt['music_tags']['source'], 'embedded_wav')
        replacement = self.root / 'replacement.m4a'
        replacement.write_bytes(box(b'moov', self.tags))
        override = self.root / 'override.m4a'
        convert(exported, override, exported.with_suffix('.scene.jsonl'), tags=replacement)
        self.assertEqual(copy_tags(override), self.tags)

    def test_audio_boxes_cannot_be_smuggled_in_as_tags(self):
        with self.assertRaisesRegex(ValueError, 'udta / meta'):
            append_source_tags(self.wav, box(b'mdat', b'not metadata'))
        self.assertNotIn(b'm4at', Wave.open(self.wav).chunks)


if __name__ == '__main__':
    unittest.main()
