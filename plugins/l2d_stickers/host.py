import asyncio
import base64
import subprocess
from pathlib import Path

from plugins.local_stickers.host import Host as StickerHost
from plugins.luvpet.host import EditorError, create_editor as mapping_editor
from plugins.luvpet.importer import parse
from plugins.l2d_stickers.loader import renderer
from plugins.l2d_stickers.environment import shared

render = renderer()


class Host(StickerHost):
    async def start(self):
        if self.installed:
            return
        await super().start()
        shared.start(self)

    async def stop(self):
        shared.stop(self)
        await super().stop()


def create_host(application):
    services = application.plugins.capabilities['expression:l2d_stickers']()
    return Host(application, bindings=(services, None, None))


def import_costumes(data):
    source = Path(data['source_path']).expanduser()
    # Integrated role folders may also reference separate transparent touch models.
    actors = sorted(source.parent.glob('[0-9]*_costume.model3.json')) if source.name == '00_integrated.model3.json' else []
    if not source.is_file():
        raise ValueError('请选择存在的角色包或模型文件')
    if not actors:
        return parse(data)
    costumes = {}
    for actor in actors:
        result = parse(dict(data, source_path=str(actor)))
        for costume in result['costumes'].values():
            key = str(len(costumes) + 1)
            costumes[key] = dict(costume, name=actor.name.split('.')[0])
    return dict(costumes=costumes, directory=str(Path(result['directory']).parent))


def create_editor(application):
    editor = mapping_editor(application, 'l2d_stickers')
    config = next(item['config'] for item in application.plugins.items if item['id'] == 'l2d_stickers')

    async def edit(operation, data):
        if operation == 'environment':
            return shared.status()
        if operation == 'check_environment':
            shared.start()
            return shared.status()
        if operation in ('compose', 'catalog'):
            try:
                path = render.resolve_costume(data['model_path'])
            except ValueError as exc:
                raise EditorError(str(exc)) from None
            return await editor(operation, dict(data, model_path=str(path)))
        try:
            if operation == 'parse':
                return await asyncio.to_thread(import_costumes, data)
            if operation == 'preview':
                fmt = data['format']
                path, cached = await asyncio.to_thread(
                    render.render, data['model_path'], data, fmt, config.get('runtime_dir'),
                    data.get('framing', config.get('framing', '全身')),
                    data.get('size', config.get(fmt.lower() + '_size')),
                    render.timing_config(lambda key, default: data.get(key, config.get(key, default))))
                content = path.read_bytes()
                return dict(cached=cached, bytes=len(content), url='data:image/' + path.suffix[1:] + ';base64,' +
                            base64.b64encode(content).decode())
        except subprocess.TimeoutExpired:
            raise EditorError('渲染超时，请检查浏览器和模型资源') from None
        except ImportError:
            raise EditorError('请安装 Pillow 和 Playwright，并执行 python -m playwright install chromium --only-shell') from None
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise EditorError(f'无法读取或渲染衣装：{exc}') from None
        raise EditorError('未知编辑操作')
    return edit
