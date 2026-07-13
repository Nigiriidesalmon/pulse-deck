import asyncio
import sys
import unittest

from pulse_deck.shared_stream import SharedFFmpegBroadcaster, StreamLaunch


class SharedStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_subscribers_share_one_process(self):
        launches = []

        def factory(genre):
            launches.append(genre)
            return StreamLaunch(
                command=[
                    sys.executable,
                    "-c",
                    (
                        "import sys,time; time.sleep(0.1); "
                        "sys.stdout.buffer.write(b'pulse-deck'); sys.stdout.flush()"
                    ),
                ]
            )

        broadcaster = SharedFFmpegBroadcaster(factory, idle_timeout_sec=1.0)
        first = await broadcaster.subscribe("DnB")
        second = await broadcaster.subscribe("DnB")

        async def collect(stream):
            chunks = []
            async for chunk in stream:
                chunks.append(chunk)
            return b"".join(chunks)

        first_data, second_data = await asyncio.gather(collect(first), collect(second))
        await broadcaster.close()

        self.assertEqual(launches, ["DnB"])
        self.assertEqual(first_data, b"pulse-deck")
        self.assertEqual(second_data, b"pulse-deck")


if __name__ == "__main__":
    unittest.main()
