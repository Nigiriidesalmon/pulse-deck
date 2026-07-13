import os
import random
import unittest
from unittest.mock import patch

import web_stream


class WebStreamTests(unittest.TestCase):
    def test_default_mix_window_is_two_tracks(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(web_stream._mix_window_size(), 2)

    def test_mix_window_cannot_exceed_hard_limit(self):
        with patch.dict(os.environ, {"DJ_MIX_WINDOW": "999"}, clear=True):
            self.assertEqual(web_stream._mix_window_size(), 3)

    def test_smart_order_only_plans_the_render_window(self):
        files = [f"track-{index}.mp3" for index in range(8)]
        metadata = {
            path: {
                "bpm": 170.0 + index,
                "camelot_key": "8A",
                "energy": 0.2 + index * 0.01,
            }
            for index, path in enumerate(files)
        }

        random.seed(7)
        with patch.object(web_stream, "_analyzed_track_map", return_value=metadata):
            ordered, mode, _basis, analyzed = web_stream._smart_order(files, limit=2)

        self.assertEqual(len(ordered), 2)
        self.assertEqual(len(set(ordered)), 2)
        self.assertEqual(mode, "AI Queue")
        self.assertEqual(analyzed, metadata)

    def test_invalid_port_uses_8080(self):
        with patch.dict(os.environ, {"DJ_PORT": "not-a-port"}, clear=True):
            self.assertEqual(web_stream._server_port(), 8080)


if __name__ == "__main__":
    unittest.main()
