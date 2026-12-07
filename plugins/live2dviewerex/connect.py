"""Run via EX tray -> Run: EX supplies its actual port as argv[1]."""
import argparse
import asyncio
import json
from pathlib import Path
import aiohttp
from aiohttp import web

async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('port', nargs='?', type=int, default=10086)
    parser.add_argument('--listen', type=int, default=10087)
    parser.add_argument('--catalog', help='Export model motion/expression keys and exit')
    args = parser.parse_args()
    if args.catalog:
        from plugin import catalog
        print(json.dumps(catalog(args.catalog), ensure_ascii=False, indent=2))
        return
    if not 1 <= args.port <= 65535 or not 1 <= args.listen <= 65535 or args.port == args.listen:
        parser.error('Invalid or overlapping ports')
    async def relay(request):
        # Bind locally and reject browser origins. No public listener or file API.
        if request.headers.get('Origin'):
            raise web.HTTPForbidden()
        async with aiohttp.ClientSession() as session:
            try:
                remote = await session.ws_connect(f'ws://127.0.0.1:{args.port}/api', max_msg_size=48*1024*1024)
            except Exception:
                raise web.HTTPBadGateway(text='Cannot connect to Live2DViewerEX')
            local = web.WebSocketResponse(max_msg_size=48*1024*1024)
            await local.prepare(request)
            async def pipe(source, target):
                async for message in source:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        await target.send_str(message.data)
                    elif message.type == aiohttp.WSMsgType.BINARY:
                        await target.send_bytes(message.data)
                    else:
                        break
            tasks = [asyncio.create_task(pipe(local, remote)), asyncio.create_task(pipe(remote, local))]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await remote.close()
                await local.close()
            return local
    app = web.Application()
    app.router.add_get('/api', relay)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', args.listen).start()
        print(f'Bandoribot ex_url = ws://127.0.0.1:{args.listen}/api -> EX {args.port}', flush=True)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()

if __name__ == '__main__':
    import sys
    if '--catalog' in sys.argv:
        from plugin import catalog
        print(json.dumps(catalog(sys.argv[sys.argv.index('--catalog') + 1]), ensure_ascii=False, indent=2))
        raise SystemExit(0)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
