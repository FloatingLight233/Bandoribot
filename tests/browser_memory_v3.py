"""Browser smoke acceptance against an isolated temporary application, no user data."""
import asyncio
import json
from pathlib import Path
import shutil
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from aiohttp import web
from playwright.async_api import async_playwright
from core.bootstrap import Application
from core.http import create_app


async def main():
    project=Path(__file__).resolve().parents[1]
    root=Path(tempfile.mkdtemp(prefix='memory-ui-',dir=project))
    shutil.copytree(project/'personas',root/'personas')
    shutil.copytree(project/'plugins',root/'plugins')
    runtime=Application(root)
    runner=web.AppRunner(create_app(runtime));await runner.setup()
    site=web.TCPSite(runner,'127.0.0.1',0);await site.start()
    port=site._server.sockets[0].getsockname()[1]
    url=f'http://127.0.0.1:{port}'
    errors=[]
    try:
        async with async_playwright() as p:
            browser=await p.chromium.launch(channel='msedge',headless=True)
            page=await browser.new_page(viewport={'width':1440,'height':1100})
            page.on('pageerror',lambda exc:errors.append(str(exc)))
            await page.goto(url+'/#memory')
            await page.get_by_role('heading',name='世界观',exact=True).wait_for()
            await page.get_by_label('新增记忆正文').fill('浏览器世界观验收')
            await page.get_by_role('button',name='保存新增记忆').click()
            await page.get_by_label('编辑记忆',exact=False).first.wait_for()
            assert await page.get_by_label('编辑记忆',exact=False).first.input_value()=='浏览器世界观验收'
            assert await page.get_by_role('button',name='生成草稿',exact=True).is_disabled()
            for label in ['角色自身','角色 × 用户','角色 × 会话']:
                await page.get_by_role('button',name=label+'（',exact=False).click()
                await page.get_by_role('heading',name=label,exact=True).wait_for()
            # Create a private conversation using the same-origin administrator API.
            result=await page.evaluate("async()=>{const r=await fetch('/api/v1/conversations',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:'UI 验收会话'})});return await r.json()}")
            key=result['key']
            await page.reload()
            await page.get_by_role('button',name='角色 × 会话（',exact=False).click()
            await page.get_by_label('新增记忆正文').fill('浏览器发言人记忆')
            await page.get_by_role('button',name='保存新增记忆').click()
            await page.get_by_label('编辑记忆',exact=False).first.wait_for()
            assert '仅发言人：local' in await page.locator('#content').inner_text()
            # Import remains a preview until the separate confirmation button is clicked.
            await page.get_by_role('button',name='世界观（',exact=False).click()
            document={'schema_version':1,'items':[{'layer':'world','content':'浏览器文件导入验收'}]}
            await page.get_by_label('导入记忆文件').set_input_files({'name':'memory.json','mimeType':'application/json','buffer':json.dumps(document).encode()})
            await page.get_by_role('button',name='服务端预览',exact=True).click()
            await page.get_by_role('button',name='确认导入已预览条目').wait_for(state='visible')
            await page.wait_for_function("() => ![...document.querySelectorAll('button')].find(b=>b.textContent==='确认导入已预览条目').disabled")
            await page.get_by_role('button',name='确认导入已预览条目').click()
            await page.get_by_label('编辑记忆',exact=False).nth(1).wait_for()
            # A deterministic test provider exercises compose UI without a paid network call.
            runtime.config.values['llm']['providers']=[{'id':'browser-test'}]
            async def compose_stub(kind,data,ctx):
                return {'items':[{'kind':'note','content':'浏览器生成草稿验收','confidence':.9,'pinned':False}]}
            runtime.aux.run=compose_stub
            await page.reload()
            await page.get_by_role('heading',name='世界观',exact=True).wait_for()
            await page.get_by_label('生成记忆的自然语言描述').fill('浏览器生成草稿验收')
            await page.get_by_role('button',name='生成草稿',exact=True).click()
            await page.wait_for_function("() => document.querySelector('textarea[aria-label=\"导入 JSON 或生成草稿\"]').value.includes('浏览器生成草稿验收')")
            assert len(runtime.store.memory_list())==3  # draft has not been written
            await page.get_by_role('button',name='服务端预览',exact=True).click()
            await page.wait_for_function("() => ![...document.querySelectorAll('button')].find(b=>b.textContent==='确认导入已预览条目').disabled")
            await page.get_by_role('button',name='确认导入已预览条目').click()
            await page.get_by_label('编辑记忆',exact=False).nth(2).wait_for()
            assert any(i.source=='compose' for i in runtime.store.memory_list())
            assert not errors,errors
            await page.screenshot(path=str(project/'memory-ui-desktop.png'),full_page=True)
            await page.set_viewport_size({'width':390,'height':844})
            await page.screenshot(path=str(project/'memory-ui-mobile.png'),full_page=True)
            width=await page.evaluate('({scroll:document.documentElement.scrollWidth,viewport:innerWidth})')
            assert width['scroll']<=width['viewport']+1,width
            await browser.close()
        print('Browser acceptance passed: four layers, CRUD, owner labels, fake compose disabled, JSON file preview + confirmed import, mobile width.')
    finally:
        await runner.cleanup();runtime.close()
        # Only remove the exact temporary application root created by this run.
        assert root.parent==project and root.name.startswith('memory-ui-')
        shutil.rmtree(root)


asyncio.run(main())
