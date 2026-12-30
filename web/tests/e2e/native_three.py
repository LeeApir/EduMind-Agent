"""Offline fixed responses for local Three.js, through the normal classroom."""

import json

from playwright.sync_api import expect

from om_course_checkpoint import verify_reopened_course

from app.services.provider_gateway import TextResult, TokenUsage

EXAMPLES = [
    ("立体几何", "geometry", "box"),
    ("天体模型", "solar", "sphere"),
]


def document(index):
    title, kind, shape = EXAMPLES[index]
    geometry = "new THREE.BoxGeometry(2, 1.4, 1.1)" if index == 0 else "new THREE.SphereGeometry(1.1, 32, 24)"
    listener = """const {action, payload} = event.data;
        const element = document.getElementById(payload.elementId);
        if (action === 'HIGHLIGHT_ELEMENT' && payload.highlight) element.classList.add('guided');
        if (action === 'ANNOTATE_ELEMENT') element.querySelector('span').textContent = payload.text;
    """ if not index else """const {type, target, content} = event.data;
        const element = document.querySelector(target);
        if (type === 'HIGHLIGHT_ELEMENT') element.classList.add('guided');
        if (type === 'ANNOTATE_ELEMENT') element.querySelector('span').textContent = content;
    """
    config = dict(
        type="visualization3d", visualizationType=kind, description=title,
        objects=[dict(id="body", type=shape)],
        interactions=[dict(type="orbit", target="camera"), dict(type="button", action="zoomIn")],
    )
    return f"""<!doctype html><html><head><style>
    body{{background:#172b40;color:white;font:20px system-ui;margin:12px}}
    .guided{{outline:3px solid gold;color:gold}}
    span{{font-size:18px;margin-left:20px}}
    canvas{{display:block}}
    button{{padding:10px}}
    </style></head><body>
    <h1 id="heading">{title}<span></span></h1><div id="stage"></div>
    <button id="zoom-in-btn">放大</button><button id="zoom-out-btn">缩小</button>
    <button id="transform">调整模型</button><button id="reset">复位</button>
    <output id="status">初始</output>
    <script type="application/json" id="widget-config">{json.dumps(config)}</script>
    <script type="importmap">{{"imports":{{
      "three":"/vendor/interactive/three@0.160.0/build/three.module.js",
      "three/addons/":"/vendor/interactive/three@0.160.0/examples/jsm/"}}}}</script>
    <script type="module">
      import * as THREE from 'three';
      import {{ OrbitControls }} from 'three/addons/controls/OrbitControls.js';
      const scene = new THREE.Scene();
      scene.background = new THREE.Color(0x172b40);
      const camera = new THREE.PerspectiveCamera(55, 2, 0.1, 100);
      camera.position.set(4, 3, 6);
      const renderer = new THREE.WebGLRenderer({{antialias:true}});
      renderer.setSize(720, 360);
      document.getElementById('stage').appendChild(renderer.domElement);
      const controls = new OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      const mesh = new THREE.Mesh({geometry}, new THREE.MeshNormalMaterial());
      scene.add(mesh);
      function animate() {{ controls.update(); renderer.render(scene, camera); requestAnimationFrame(animate); }}
      animate();
      document.getElementById('zoom-in-btn').onclick = () => camera.position.multiplyScalar(.8);
      document.getElementById('zoom-out-btn').onclick = () => camera.position.multiplyScalar(1.25);
      document.getElementById('transform').onclick = () => {{
        mesh.scale.set(1.5, .8, 1);
        document.getElementById('status').textContent = '模型已变化';
      }};
      document.getElementById('reset').onclick = () => {{
        camera.position.set(4, 3, 6); mesh.scale.set(1,1,1);
        document.getElementById('status').textContent = '初始';
      }};
      let deliveries = 0;
      window.addEventListener('message', event => {{
        document.getElementById('heading').dataset.count = String(++deliveries);
        {listener}
      }});
    </script></body></html>"""


class ThreeAdapter:
    def __init__(self):
        self.index = 0
        self.calls = []

    async def generate_text(self, request):
        system, user = [m.content for m in request.messages]
        title, kind, _ = EXAMPLES[self.index]
        if "edumind.course-handout.v1" in system:
            data = json.loads(user[user.index("{"):])
            value = dict(version="edumind.course-handout.v1", summary=title, reading=[],
                         core=[dict(title=title, paragraphs=[title], outlineIds=[o["id"] for o in data["outlines"]])],
                         cases=[dict(outlineId="three", question="如何观察模型？")],
                         reflection=dict(question="如何观察？", hint="旋转", analysis=title))
        elif system.startswith("# Scene Outline Generator"):
            value = dict(courseTitle=title, languageDirective="中文", outlines=[
                dict(id="three", type="interactive", widgetType="visualization3d", title=title,
                     description=title, keyPoints=[title], widgetOutline=dict(visualizationType=kind)),
                dict(id="recap", type="slide", title="回顾", description=title, keyPoints=[title]),
            ])
        elif system.startswith("# 3D Visualization Content Generator"):
            assert "/vendor/interactive/three@0.160.0/" in system
            value = document(self.index)
        elif system.startswith("# Interactive Scene Action Generator"):
            assert "heading" in user
            value = [
                dict(type="action", name="widget_highlight", params=dict(target="#heading")),
                dict(type="action", name="widget_annotation",
                     params=dict(target="#heading", content="拖动旋转模型")),
                dict(type="text", content="旋转和缩放模型。"),
            ]
        elif system.startswith("# Slide Content Generator"):
            value = dict(elements=[dict(type="text", left=50, top=50, width=800, height=100,
                                       content=f"<p>{title}</p>", defaultFontName="Arial",
                                       defaultColor="#17233a")])
        else:
            assert system.startswith("# Slide Action Generator")
            value = [dict(type="text", content=title)]
        self.calls.append(system.splitlines()[0])
        return TextResult(value if isinstance(value, str) else json.dumps(value), "fixed", TokenUsage(15, 8))


def replay(page, args, adapter, base):
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
    frame = page.frame_locator(".progressive-stage iframe")
    widget = frame.frame_locator("iframe")

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    for index, (title, _, _) in enumerate(EXAMPLES):
        calls_before = len(adapter.calls)
        adapter.index = index
        page.goto(base)
        page.wait_for_load_state("networkidle")
        page.get_by_label("这次学习的目标").fill(title)
        with page.expect_response(lambda r: r.url.endswith("/om-course-jobs") and r.request.method == "POST") as created:
            page.locator(".goal-composer").get_by_role("button", name="进入课堂", exact=True).click()
        cid = created.value.json()["course_id"]
        url = f"{base}/courses/{cid}/classroom"
        expect(page.locator(".progressive-header")).to_contain_text("课堂已就绪", timeout=20000)
        data = page.evaluate("async id => (await (await fetch('/api/om-course-jobs/'+id+'/classroom')).json()).classroom.scenes[0].content.data", cid)
        assert data["html"] == document(index)
        expect(widget.locator("canvas")).to_be_visible(timeout=15000)
        button_play = page.locator(".progressive-navigation [data-testid=play-toggle]")
        button_play.click()
        heading = widget.locator("#heading")
        expect(heading).to_have_class("guided")
        expect(heading.locator("span")).to_have_text("拖动旋转模型")
        expect(heading).to_have_attribute("data-count", "2")
        instance = widget.owner.get_attribute("data-instance")
        assert instance
        page.screenshot(path=args.output / f"teacher-{index}.png")
        canvas = widget.locator("canvas")
        before = canvas.screenshot()
        box = canvas.bounding_box()
        page.mouse.move(box["x"] + 300, box["y"] + 140)
        page.mouse.down()
        page.mouse.move(box["x"] + 460, box["y"] + 170, steps=12)
        page.mouse.up()
        page.wait_for_timeout(500)
        rotated = canvas.screenshot()
        assert before != rotated
        widget.get_by_role("button", name="放大").click()
        page.wait_for_timeout(250)
        assert rotated != canvas.screenshot()
        widget.get_by_role("button", name="调整模型").click()
        expect(widget.locator("#status")).to_have_text("模型已变化")
        page.screenshot(path=args.output / f"three-{index}.png")
        expect(heading).to_have_attribute("data-count", "2")
        old = canvas.element_handle().owner_frame()
        button("下一页").click()
        expect(frame.get_by_test_id("scene-title")).to_have_text("回顾")
        assert old.is_detached()
        button("上一页").click()
        expect(widget.locator("#status")).to_have_text("初始")
        assert widget.owner.get_attribute("data-instance") != instance
        widget.owner.evaluate("""(el, old) => {
          const scene = JSON.parse(document.getElementById('openmaic-classroom').textContent).scenes[0];
          for (const params of [{instance:old}, {target:'#status'}, {sequence:2}]) {
            el.contentWindow.postMessage({type:'HIGHLIGHT_ELEMENT',target:'#heading',
              widgetSceneId:scene.id,instance:el.dataset.instance,sequence:1,...params},'*');
          }
        }""", instance)
        button_play.click()
        expect(heading).to_have_class("guided")
        expect(heading.locator("span")).to_have_text("拖动旋转模型")
        expect(heading).to_have_attribute("data-count", "2")
        page.reload()
        expect(page).to_have_url(url)
        expect(widget.locator("canvas")).to_be_visible(timeout=15000)
        verify_reopened_course(page, created.value.json(), 2, len(adapter.calls) - calls_before)
        print(f"PASS {title}: WebGL drawing, orbit, zoom, manipulation, teardown, reopen", flush=True)

    # Browser without WebGL, then a fresh page without the bundled asset.
    browser = page.context.browser
    state = page.context.storage_state()
    no_gl = browser.new_context(storage_state=state).new_page()
    no_gl.add_init_script("""HTMLCanvasElement.prototype.getContext = new Proxy(
      HTMLCanvasElement.prototype.getContext, {apply(target, receiver, args) {
        return /webgl/.test(args[0]) ? null : Reflect.apply(target, receiver, args);
      }});""")
    no_gl.goto(url)
    expect(no_gl.get_by_role("alert").first).to_contain_text("WebGL 不可用", timeout=15000)
    no_gl.get_by_role("button", name="下一页", exact=True).click()
    expect(no_gl.frame_locator(".progressive-stage iframe").get_by_test_id("scene-title")).to_have_text("回顾")
    no_gl.close()
    missing = browser.new_context(storage_state=state).new_page()
    missing.route("**/*", lambda route: route.abort() if "/assets/" in route.request.url
                  and "virtual_edumind-three-runtime" in route.request.url else route.continue_())
    missing.goto(url)
    expect(missing.get_by_role("alert").first).to_contain_text("三维本地资源不可用", timeout=15000)
    missing.close()
    assert all(r.startswith(base + "/") and "/vendor/interactive/" not in r for r in requests)
    print("PASS WebGL unavailable, missing bundle, no external module requests", flush=True)
