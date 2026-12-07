"""Observe ViewerEX messages without changing models, motions or expressions."""
import argparse
import asyncio
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import queue
import sys
import threading
import time

import aiohttp

TZ = timezone(timedelta(hours=8))


class Recorder:
    def __init__(self, directory):
        directory = Path(directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(TZ).strftime('%Y%m%d-%H%M%S-%f')
        self.json_path = directory / (stamp + '.jsonl')
        self.text_path = directory / (stamp + '.log')
        self.json_file = self.json_path.open('x', encoding='utf-8')
        self.text_file = self.text_path.open('x', encoding='utf-8')
        self.sequence = 0
        self.started = time.monotonic()

    def write(self, kind, **data):
        self.sequence += 1
        row = {'time': datetime.now(TZ).isoformat(timespec='milliseconds'),
               'elapsed_seconds': round(time.monotonic()-self.started, 3),
               'sequence': self.sequence, 'kind': kind, **data}
        self.json_file.write(json.dumps(row, ensure_ascii=False)+'\n'); self.json_file.flush()
        line = row['time']+' ['+kind+'] '+json.dumps(data, ensure_ascii=False)
        self.text_file.write(line+'\n'); self.text_file.flush()
        print(line, flush=True)
        return row

    def close(self):
        self.json_file.close(); self.text_file.close()


def describe(raw):
    """Retain all fields and unknown message/event types; never guess outfit state."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return {'raw': raw, 'parsed': None}
    result = {'raw': raw, 'parsed': value}
    if isinstance(value, dict) and value.get('msg') == 10002:
        data = value.get('data')
        if isinstance(data, dict):
            result['event'] = {key: data.get(key) for key in ('type','id','modelId','hitArea')}
    return result


def read_markers(markers):
    # A daemon reader avoids blocking shutdown on a pending input() executor job.
    for line in sys.stdin:
        markers.put(line.strip() or '手动标记')


async def watch(url, recorder, markers, *, duration=0, reconnect=3):
    started = time.monotonic()
    connection_id = 0
    total_messages = 0
    total_events = 0
    try:
        async with aiohttp.ClientSession() as session:
            while not duration or time.monotonic()-started < duration:
                connection_id += 1
                recorder.write('connecting', url=url, connection=connection_id)
                try:
                    async with session.ws_connect(url, timeout=8, max_msg_size=16*1024*1024, autoping=True) as ws:
                        recorder.write('connected', connection=connection_id)
                        registration = {'msg':10000,'msgId':connection_id}
                        await asyncio.wait_for(ws.send_json(registration), 5)
                        recorder.write('sent', message=registration, connection=connection_id)
                        acknowledged = False
                        ack_warned = False
                        connected_at = time.monotonic()
                        last_message = connected_at
                        last_status = connected_at
                        try:
                            while not duration or time.monotonic()-started < duration:
                                while not markers.empty():
                                    recorder.write('marker', text=markers.get_nowait(), connection=connection_id)
                                now = time.monotonic()
                                if not acknowledged and not ack_warned and now-connected_at >= 5:
                                    recorder.write('registration_unconfirmed', connection=connection_id,
                                                   note='5 秒内未收到 10000 注册回应，当前不能确认监听已注册')
                                    ack_warned = True
                                if now-last_status >= 10:
                                    recorder.write('status', connection=connection_id, registered=acknowledged,
                                                   messages=total_messages, events=total_events,
                                                   quiet_seconds=round(now-last_message,1))
                                    last_status = now
                                try:
                                    message = await ws.receive(timeout=1)
                                except asyncio.TimeoutError:
                                    continue
                                if message.type == aiohttp.WSMsgType.TEXT:
                                    last_message = time.monotonic(); total_messages += 1
                                    details = describe(message.data)
                                    parsed = details.get('parsed')
                                    if isinstance(parsed,dict):
                                        if parsed.get('msg')==10000 and parsed.get('msgId')==connection_id and 'error' not in parsed:
                                            acknowledged = True
                                        if parsed.get('msg')==10002: total_events += 1
                                    recorder.write('received', connection=connection_id, **details)
                                elif message.type == aiohttp.WSMsgType.BINARY:
                                    recorder.write('binary', connection=connection_id, hex=message.data.hex())
                                elif message.type == aiohttp.WSMsgType.ERROR:
                                    raise ConnectionError(str(ws.exception()))
                                elif message.type in (aiohttp.WSMsgType.CLOSE,aiohttp.WSMsgType.CLOSED,aiohttp.WSMsgType.CLOSING):
                                    recorder.write('disconnected', connection=connection_id, code=ws.close_code)
                                    break
                        finally:
                            if not ws.closed:
                                unregister = {'msg':10001,'msgId':connection_id}
                                try:
                                    await asyncio.wait_for(ws.send_json(unregister), 2)
                                    recorder.write('sent', message=unregister, connection=connection_id)
                                except (OSError, RuntimeError, asyncio.TimeoutError):
                                    pass
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as error:
                    recorder.write('connection_error', connection=connection_id, error=type(error).__name__, detail=str(error))
                if duration and time.monotonic()-started >= duration: break
                recorder.write('reconnect_wait', seconds=reconnect, note='断线期间事件无法补回，重连后重新注册')
                await asyncio.sleep(min(reconnect, max(0,duration-(time.monotonic()-started))) if duration else reconnect)
    finally:
        while not markers.empty(): recorder.write('marker', text=markers.get_nowait())
        recorder.write('stopped', messages=total_messages, events=total_events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('port', nargs='?', type=int, default=10086, help='EX tray Run may supply actual port')
    parser.add_argument('--url', help='e.g. ws://127.0.0.1:10087/api for connect.cmd relay')
    parser.add_argument('--log-dir', type=Path, default=Path(__file__).resolve().parents[2]/'data'/'live2dviewerex'/'event-logs')
    parser.add_argument('--duration', type=float, default=0, help='0 = until Ctrl+C; otherwise seconds')
    parser.add_argument('--reconnect', type=float, default=3)
    args = parser.parse_args()
    if not 1<=args.port<=65535 or args.duration<0 or args.reconnect<1: parser.error('Invalid port or duration/reconnect interval')
    url = args.url or f'ws://127.0.0.1:{args.port}/api'
    if not url.startswith(('ws://','wss://')): parser.error('Expected ws:// or wss:// URL')
    if hasattr(sys.stdout,'reconfigure'): sys.stdout.reconfigure(errors='backslashreplace')
    recorder = Recorder(args.log_dir)
    markers = queue.Queue()
    print('JSONL: '+str(recorder.json_path)+'\nLOG: '+str(recorder.text_path), flush=True)
    print('输入说明并回车可加时间标记（如：准备换常服）。按 Ctrl+C 结束。', flush=True)
    recorder.write('started', url=url, note='只发送 10000 注册和 10001 取消注册；所有接收报文原样保留')
    threading.Thread(target=read_markers,args=(markers,),daemon=True).start()
    try:
        asyncio.run(watch(url,recorder,markers,duration=args.duration,reconnect=args.reconnect))
    except KeyboardInterrupt:
        recorder.write('interrupted')
    finally:
        recorder.close()


if __name__ == '__main__': main()
