import argparse
import asyncio
from pathlib import Path
import uuid
import os
import sys
from core.bootstrap import Application
from core.contracts import RawInput, TrustedInvocation
from core.observability import configure_logging, redact


async def run(args):
    app = Application(args.root, config_path=args.config)
    try:
        await app.start()
        async def approve(tool,arguments):
            print(redact(f'批准工具 {tool} 参数 {arguments!r}？ [y/N] '),flush=True)
            if not sys.stdin.isatty():return False
            entered=[]
            while True:
                if os.name=='nt':
                    import msvcrt
                    if msvcrt.kbhit():
                        answer=msvcrt.getwch()
                        if answer in ('\r','\n'):print();return ''.join(entered).strip().lower()=='y'
                        if answer=='\b':
                            if entered:entered.pop();print('\b \b',end='',flush=True)
                        elif answer.isprintable() and len(entered)<10:entered.append(answer);print(answer,end='',flush=True)
                else:
                    import select
                    if select.select([sys.stdin],[],[],0)[0]:return sys.stdin.readline().strip().lower()=='y'
                await asyncio.sleep(.1)
        app.approvals.cli_prompt=approve
        async def turn(text):
            result = await app.kernel.handle(RawInput('cli', uuid.uuid4().hex, 'private', args.conversation, 'local', text),
                invocation=TrustedInvocation('user','cli' if args.message is None else 'deny'))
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
        await app.stop()
        app.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--message')
    parser.add_argument('--conversation', default='console')
    parser.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], default='INFO')
    args = parser.parse_args()
    configure_logging(args.log_level)
    raise SystemExit(0 if asyncio.run(run(args)) else 1)


if __name__ == '__main__':
    main()
