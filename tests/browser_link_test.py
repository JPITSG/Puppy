#!/usr/bin/env python3
"""Opt-in: how late a browser's live view is over slower links (no quota).

A real managed browser paints an animated, scrolling page without pause; a
viewer that answers as the console does reads it through the production
websocket. Linux only, as root, with iproute2: the run happens in a network
namespace of its own, whose loopback `tc netem` gives each link's rate and
round trip, so nothing outside it is slowed down. The delay of a frame is from
the moment the node had it to the moment the viewer did; the CPU share is the
node's and the viewer's together, without Chromium's. Results are observations,
not pass/fail thresholds.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from tests.scratch import private_root  # noqa: E402

LINKS = {           # name: (Mbit/s, round trip in ms); 0 is loopback as it is
    "none": (0, 0), "gigabit": (1000, 1), "wifi": (50, 10), "far": (200, 150),
    "mobile": (15, 50), "slow": (4, 60)}
PAGE = """<!doctype html><title>Link fixture</title><style>
body{margin:0;background:#182030;color:#edf2ff;font:16px system-ui}
main{max-width:1000px;margin:auto;padding:50px 24px}
#count{position:fixed;right:8px;top:8px;background:#000}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
.card{height:130px;padding:16px;border-radius:12px;background:#28364f}
</style><b id=count></b><main><div class=grid></div><article></article></main><script>
document.querySelector('.grid').innerHTML=Array.from({length:12},(_,i)=>
 '<div class=card>Project '+(i+1)+'</div>').join('');
document.querySelector('article').innerHTML=Array.from({length:60},(_,i)=>
 '<h2>Section '+(i+1)+'</h2><p>'+('A practical guide to arranging a workspace, '+
 'reviewing changes, and keeping track of activity. ').repeat(8)+'</p>').join('');
let y=0,step=6,frames=0;
(function paint(){y+=step;if(y>6000||y<0)step=-step;scrollTo(0,y);
 count.textContent=++frames;requestAnimationFrame(paint);})();
</script>"""


def shape(port: int, mbit: int, trip: int) -> None:
    """Give both directions of the viewer's connection a link of their own."""
    subprocess.run(["tc", "qdisc", "del", "dev", "lo", "root"],
                   stderr=subprocess.DEVNULL, check=False)
    if not mbit:
        return

    def tc(command: str) -> None:
        subprocess.run(["tc"] + command.split(), check=True)

    tc("qdisc add dev lo root handle 1: prio bands 3 priomap" + " 2" * 16)
    for band, side in ((1, "sport"), (2, "dport")):
        tc("qdisc add dev lo parent 1:{} netem delay {}ms rate {}mbit limit 4000".format(
            band, trip / 2, mbit))
        tc("filter add dev lo protocol ip parent 1: prio 1 u32 "
           "match ip {} {} 0xffff flowid 1:{}".format(side, port, band))


async def watch(http, url: str, sent: dict, seconds: float, silent: bool) -> tuple:
    """Look on like a console, which offers compression as browsers do; each
    frame's delay in ms, the bytes, and this process's share of a CPU."""
    import aiohttp
    delays, size, mark, cpu = [], 0, 0, None
    async with http.ws_connect(url, max_msg_size=1 << 25, compress=15) as ws:
        await ws.send_json({"type": "viewport", "width": 1168, "height": 774})
        begin = time.monotonic() + 2        # past the first frames' slow start
        while time.monotonic() < begin + seconds:
            message = await ws.receive(timeout=15)
            now = time.monotonic()
            if cpu is None and now >= begin:
                cpu = time.process_time()
            if message.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(message.data)
                if data.get("type") == "frame_mark" and not silent:
                    mark = data["id"]
                    await ws.send_json({"type": "frame_mark", "id": mark})
                continue
            assert message.type == aiohttp.WSMsgType.BINARY, message
            if mark:
                await ws.send_json({"type": "frame_ack", "id": mark})
            made = sent.get(hashlib.md5(message.data).digest())
            if made is not None and now >= begin:
                delays.append((now - made) * 1000)
                size += len(message.data)
    return sorted(delays), size, (time.process_time() - cpu) / seconds


async def main(args) -> None:
    root = private_root("browser-link-")
    os.environ["PUPPY_DATA"] = str(root)
    from aiohttp import ClientSession, web
    from puppy import browser, config
    sent = {}
    forward = browser._Viewer.send_frame

    def noted(viewer, frame):
        sent[hashlib.md5(frame).digest()] = time.monotonic()
        return forward(viewer, frame)

    async def page(_request):
        return web.Response(text=PAGE, content_type="text/html")

    browser._Viewer.send_frame = noted
    config.set_value("browser.enabled", True)
    app = web.Application()
    browser.register(app)
    app.router.add_get("/page", page)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        manager = await browser.manager().create()
        await manager.call("Page.navigate", {"url": "http://127.0.0.1:{}/page".format(port)},
                           session=manager.page_session)
        async with ClientSession() as http:
            for name in args.link or LINKS:
                mbit, trip = LINKS[name]
                shape(port, mbit, trip)
                sent.clear()
                delays, size, cpu = await watch(
                    http, "http://127.0.0.1:{}/api/ws/browser/{}".format(
                        port, manager.browser_id), sent, args.seconds, args.silent)
                shape(port, 0, 0)
                print(json.dumps({
                    "link": name, "mbit": mbit, "round_trip_ms": trip,
                    "answers": not args.silent,
                    "fps": round(len(delays) / args.seconds, 1),
                    "delay_p50_ms": round(statistics.median(delays)),
                    "delay_p95_ms": round(delays[int(len(delays) * 0.95)]),
                    "frame_kb": round(size / len(delays) / 1024),
                    "cpu_percent": round(cpu * 100)}), flush=True)
    finally:
        await browser.shutdown()
        await runner.cleanup()
        shutil.rmtree(str(root), ignore_errors=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--link", action="append", choices=sorted(LINKS),
                        help="only this link (repeatable)")
    parser.add_argument("--seconds", type=float, default=4.0)
    parser.add_argument("--silent", action="store_true",
                        help="answer nothing, as a console from before the marks")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if not options.inside:
        if os.geteuid() != 0 or not all(map(shutil.which, ("unshare", "ip", "tc"))):
            raise SystemExit("needs root on Linux, with unshare and iproute2")
        os.execvp("unshare", ["unshare", "-n", "sh", "-c",
                              "ip link set lo up mtu 1500 && exec \"$@\"", "sh",
                              sys.executable, os.path.abspath(__file__), "--inside"]
                  + sys.argv[1:])
    asyncio.run(main(options))
