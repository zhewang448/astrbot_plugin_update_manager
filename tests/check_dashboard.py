"""Exercise dashboard pages with an isolated SDK and no network requests."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[1]
BRIDGE = r"""
const state={plan_id:'current',items:[
['明日方舟角色语音','mrfz','3.8.3','4.0.0','release'],
['罗德岛行动终端','ark_calendar','1.4.1','2.0.0','repository'],
['插件更新管理器','update_manager','3.2.0','3.2.0','market'],
['定时提醒','reminder','1.9.1','2.0.0','repository','需要更高版本的 AstrBot'],
['图片工具箱','toolbox','1.7.1','1.7.1','market'],
['音乐点播','music','2.1.0','2.1.0','custom']
].map(([label,key,version,online,source,blocked])=>({name:"astrbot_plugin_"+key,repository:"astrbot/astrbot_plugin_"+key,ref:source==="release"?"v"+online:"main",sha:"f29c451",label,version,online,source,blocked,available:!blocked&&online!==version})),
last_check:"2026-12-12T12:22:05",maintenance_window:"02:00 – 04:00",locks:{astrbot_plugin_toolbox:"1.7.1"},history:[{name:"语音",action:"update",time:"2026-12-12T12:23:11",ok:false,message:"同步失败"}],backups:[{name:"astrbot_plugin_mrfz",version:"3.8.3",id:"abc",size:98025}]};
state.items[0].dependency_note="依赖待安装前确认";
state.framework={enabled:true,current:"v4.30.5",blocked:"CLI 仅检查，不可在应用内安装"};
state.framework_plan={id:"framework-plan",target:"v4.31.0",notes:"离线版本说明"};
window.AstrBotPluginPage={ready:async()=>{},apiGet:async()=>state,apiPost:async(path,body)=>{window.body=body;return {state,message:"已完成",local:"示例",remote:"示例"}}};
"""
THEME_MOCK = r"""
(() => {
 const sdk=window.AstrBotPluginPage, get=sdk.apiGet, post=sdk.apiPost;
 sdk.onContext=handler=>{window.setHost=dark=>{
    document.documentElement.dataset.theme=dark?"dark":"light";
    handler({isDark:dark});
 }; window.setHost(false)};
 sdk.apiGet=async(p,q)=>p==="page/appearance"?{mode:sessionStorage.mode||"auto"}:get(p,q);
 sdk.apiPost=async(p,b)=>{
    if(p!=="page/appearance")return post(p,b);
    sessionStorage.mode=b.mode;return b;
 };
})();
"""
OUTPUT = Path(sys.argv[1])
OUTPUT.mkdir(exist_ok=True, parents=True)
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for style in ("maintenance",):
        for width in (1440, 390):
            page = browser.new_page(
                viewport={"width": width, "height": 950},
                reduced_motion="reduce" if width == 390 else "no-preference",
            )
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.add_init_script(BRIDGE + THEME_MOCK)
            page.route(
                "**/*",
                lambda route: route.fulfill(
                    path=REPO / "pages" / route.request.url.split("test.local/")[-1]
                ),
            )
            page.goto(f"https://test.local/{style}/index.html")
            click = page.locator

            def capture(name):
                """Record layout once entry animations have settled.

                Args:
                    name: Output screenshot stem.
                """
                page.wait_for_timeout(580)
                assert not errors, errors
                assert page.evaluate(
                    "document.documentElement.scrollWidth<=innerWidth"
                ), (name, width)
                page.screenshot(
                    path=OUTPUT / f"{style.split('/')[-1]}-{width}-{name}.png"
                )

            click("#query").wait_for()
            assert "依赖待安装前确认" in click("#rows").inner_text()
            click("[data-view=sources]").click()
            assert "依赖待安装前确认" in click("#source-rows").inner_text()
            click("[data-view=framework]").click()
            assert "CLI 仅检查" in click(".framework").inner_text()
            assert "v4.31.0" in click(".framework").inner_text()
            assert click("[data-act=framework_check]").is_visible()
            assert click("[data-act=framework_update]").count() == 0
            click("[data-view=home]").click()
            capture("home")
            for appearance in ("light", "dark"):
                click("#choose-mode").click()
                click(f"[data-mode={appearance}]").click()
                page.wait_for_function(
                    "v=>document.documentElement.dataset.appearance===v", arg=appearance
                )
                page.evaluate("v=>setHost(v==='light')", appearance)
                assert (
                    page.evaluate("document.documentElement.dataset.theme")
                    == appearance
                )
                capture("home-" + appearance)

            click("#all").check()
            click("#query").fill("mrfz")
            click("#all").uncheck()
            click("#query").fill("")
            assert click("#all").evaluate("el => el.indeterminate")
            assert click("[data-select]:checked").get_attribute("data-select") == (
                "astrbot_plugin_ark_calendar"
            )
            click("#query").fill("mrfz")
            click("#all").check()
            click("#apply").click()
            click("#confirm").click()
            page.wait_for_function(
                "window.body?.plan_id==='current'&&window.body.selected.length===2"
            )
            # The hidden selection remains until it stops being updatable.
            page.evaluate("""async () => {
                const snapshot = await window.AstrBotPluginPage.apiGet("page/overview");
                snapshot.items.find(i => i.name === "astrbot_plugin_ark_calendar").available = false;
            }""")
            click("[data-act=reload]").click()
            assert click("#apply").inner_text() == "更新选中 (1)"
            assert click("[data-select$=mrfz]").is_checked()
            click("#query").fill("mrfz")
            assert click("#rows .plugin").count() == 1
            click("[data-act=changelog]").click()
            click("#cancel").click()
            click("[data-view=backups]").click()
            click("[data-act=rollback]").click()
            click("#cancel").click()
            page.wait_for_function("window.body?.action==='changelog'")
            for name in ("locks", "history", "home"):
                click(f"[data-view={name}]").click()
            click("[data-act=check]").click()
            page.wait_for_function("window.body?.action==='check'")
            assert not errors, errors
            print(style, width, "passed")
            page.reload()
            page.wait_for_function(
                "document.documentElement.dataset.appearance==='dark'"
            )
            click("#choose-mode").click()
            click("[data-mode=auto]").click()
            page.wait_for_function(
                "document.documentElement.dataset.appearance==='auto'"
            )
            for dark in (True, False):
                page.evaluate("v=>setHost(v)", dark)
                assert page.evaluate("document.documentElement.dataset.theme") == (
                    "dark" if dark else "light"
                )
            assert not errors, errors
            page.close()
    browser.close()
