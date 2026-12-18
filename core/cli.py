import argparse
import asyncio
from pathlib import Path
import uuid
import os
import sys


async def run(args):
    from core.launch import WorkspaceLock, WorkspaceBusy
    from core.multicore import CoreManager
    from core.contracts import RawInput, TrustedInvocation
    from core.observability import redact
    root = args.root.resolve()
    lock = WorkspaceLock(root, config=args.config)
    try:
        lock.acquire()
    except WorkspaceBusy:
        print('此工作区已有管理服务或 CLI 在运行。请通过 WebUI 的当前核心发送消息。', file=sys.stderr)
        return False
    manager = None
    try:
        manager = CoreManager(root, args.config)
        cid = 'default' if 'default' in manager.slots else next(iter(manager.slots))
        await manager.start(cid)
        app = manager.slots[cid].runtime
        async def approve(tool, arguments):
            print(redact(f'批准工具 {tool} 参数 {arguments!r}？ [y/N] '), flush=True)
            if not sys.stdin.isatty():
                return False
            entered = []
            while True:
                if os.name == 'nt':
                    import msvcrt
                    if msvcrt.kbhit():
                        answer = msvcrt.getwch()
                        if answer in ('\r', '\n'):
                            print()
                            return ''.join(entered).strip().lower() == 'y'
                        if answer == '\b':
                            if entered:
                                entered.pop()
                                print('\b \b', end='', flush=True)
                        elif answer.isprintable() and len(entered) < 10:
                            entered.append(answer)
                            print(answer, end='', flush=True)
                else:
                    import select
                    if select.select([sys.stdin], [], [], 0)[0]:
                        return sys.stdin.readline().strip().lower() == 'y'
                await asyncio.sleep(.1)
        app.approvals.cli_prompt = approve
        async def turn(text):
            result = await app.kernel.handle(RawInput('cli', uuid.uuid4().hex, 'private', args.conversation, 'local', text),
                invocation=TrustedInvocation('user', 'cli' if args.message is None else 'deny'))
            if result.committed and result.committed.accepted:
                print(result.committed.accepted.text)
            print(f'[{result.outcome}] turn_id={result.turn_id}' + (' ' + result.error if result.error else ''))
            return result.outcome in ('ok', 'wait', 'silent')
        if args.message is not None:
            return await turn(args.message)
        print('Bandoribot · 输入 /quit 退出；/persona list 查看人格。')
        while True:
            text = await asyncio.to_thread(input, '> ')
            if text == '/quit':
                return True
            await turn(text)
    finally:
        if manager is not None:
            await manager.close()
        lock.release()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--message')
    parser.add_argument('--conversation', default='console')
    parser.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], default='INFO')
    parser.add_argument('--migration-report', action='store_true',
                        help='只读输出数据库版本、旧关系隔离与 v4 迁移报告，不执行迁移')
    args = parser.parse_args()
    from core.observability import configure_logging
    configure_logging(args.log_level)
    if args.migration_report:
        import json
        from core.services.m2_storage import inspect_database
        print(json.dumps(inspect_database(args.root / 'data' / 'chatbot.sqlite3'),
                         ensure_ascii=False, indent=2))
        raise SystemExit(0)
    raise SystemExit(0 if asyncio.run(run(args)) else 1)


if __name__ == '__main__':
    main()
