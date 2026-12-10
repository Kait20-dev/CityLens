"""RC1 real LOCAL API/browser acceptance; all outputs stay in the private bundle."""

import json
import math
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from rc1 import BUNDLE, ROOT, api, compose, settings
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait

BASE = "http://127.0.0.1:15173"
ENV = settings()
results = {}


def http(path, body=None, origin=None):
    headers = {"Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    request = Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as e:
        response = e
    with response:
        return response.code, response.read()


assert api("/api/v1/info")["synthetic"] is False
cameras = api("/api/v1/cameras")
assert len(cameras) == 10
for n in range(1, 11):
    g = api(f"/api/v1/cameras/drivehack-{n:02}/zones/control-roi/geometry")
    if n == 2:
        assert g["length_m"] > 0 and g["width_m"] is None and g["area_m2"] is None
    elif n == 7:
        assert abs(g["area_m2"] - 66.033413339829) < 1e-8
    else:
        assert all(g[k] is None for k in ["length_m", "width_m", "area_m2"])
telemetry = {}
for n in (2, 7):
    t = api(f"/api/v1/cameras/drivehack-{n:02}/telemetry")
    assert t["execution_provider"] == "CPU" and t["processed_frames"] == 60
    telemetry[str(n)] = {
        k: t[k]
        for k in [
            "processed_frames",
            "inference_fps",
            "processing_latency_ms",
            "source_fps",
        ]
    }
interval = json.loads((BUNDLE / "interval.json").read_text())
dashboard = api("/api/v1/dashboard?" + urlencode(interval))
report = json.loads((BUNDLE / "materials/report.json").read_text())
for key, value in dashboard["metrics"].items():
    expected = report["document"]["analysis"]["metrics"][key]
    if isinstance(value, float) and isinstance(expected, (float, int)):
        assert math.isclose(value, expected, rel_tol=1e-9, abs_tol=1e-9), key
    else:
        assert value == expected, key
assert len(dashboard["resources"]["/api/v1/cameras"]) == 10
assert (
    dashboard["resources"]["/api/v1/cameras/drivehack-02/zones/control-roi/analytics"][
        "density_per_m2"
    ]
    is None
)
results["real_local"] = {
    "cameras": 10,
    "telemetry": telemetry,
    "dashboard_reports_metrics_equal": True,
    "unavailable_metrics_remain_null": True,
}
for path in [
    "/media/drivehack-07/processed.mp4",
    "/media/drivehack-07/index.m3u8",
    "/media/drivehack-07/part000.ts",
]:
    assert http(path)[0] == 401
assert http("/media/drivehack-07/%2e%2e/processed.mp4")[0] in (400, 404)
assert (
    http(
        "/api/v1/operator/session",
        {"password": ENV["CITYLENS_OPERATOR_PASSWORD"]},
        "http://hostile.invalid",
    )[0]
    == 403
)
for p in (ROOT / "frontend/dist/assets").glob("*.js"):
    assert ENV["CITYLENS_SERVICE_TOKEN"] not in p.read_text()
options = Options()
for arg in [
    "--headless=new",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--window-size=1440,1000",
    "--autoplay-policy=no-user-gesture-required",
    "--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=127.0.0.1;localhost",
]:
    options.add_argument(arg)
options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
options.binary_location = "/usr/bin/chromium"
driver = webdriver.Chrome(service=Service("/usr/bin/chromedriver"), options=options)
wait = WebDriverWait(driver, 35)


def click(text):
    wait.until(
        lambda d: d.find_element(
            By.XPATH,
            f"//button[normalize-space(.)='{text}' or text()[normalize-space(.)='{text}']]",
        )
    ).click()


def camera():
    click("Камеры")
    select = wait.until(
        lambda d: d.find_element(By.CSS_SELECTOR, "select[aria-label='Выбрать камеру']")
    )
    Select(select).select_by_value("drivehack-07")
    wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, ".camera-preview video"))
    driver.execute_script(
        "document.querySelector('.camera-preview video').muted=true;document.querySelector('.camera-preview video').play()"
    )
    wait.until(
        lambda d: d.execute_script(
            "const v=document.querySelector('.camera-preview video');return v&&v.currentTime>1&&v.videoWidth>0&&!v.error"
        )
    )
    return driver.execute_script(
        "const v=document.querySelector('.camera-preview video');return {time:v.currentTime,width:v.videoWidth,error:v.error?.code||null,src:v.currentSrc}"
    )


try:
    driver.get(BASE)
    wait.until(lambda d: "Organizer scene" in d.find_element(By.TAG_NAME, "body").text)
    click("Отчёты")
    password = wait.until(
        lambda d: d.find_element(By.CSS_SELECTOR, "input[type=password]")
    )
    password.send_keys(ENV["CITYLENS_OPERATOR_PASSWORD"])
    click("Войти")
    wait.until(lambda d: "Вход выполнен" in d.find_element(By.TAG_NAME, "body").text)
    cookie = driver.get_cookie("citylens_operator")
    assert cookie and cookie["httpOnly"] and cookie["sameSite"] == "Strict"
    assert "citylens_operator" not in driver.execute_script("return document.cookie")
    click("Сформировать")
    pre = wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, "section pre"))
    document = json.loads(pre[0].text)
    assert document["analysis"]["synthetic"] is False
    results["reports_ui"] = {"generated": True, "generation": document["generation"]}
    driver.save_screenshot(str(BUNDLE / "logs/reports-ui.png"))
    playlist = ROOT / "media.local/drivehack-07/index.m3u8"
    hidden = playlist.with_suffix(".acceptance-hidden")
    playlist.rename(hidden)
    time.sleep(5.2)  # Existing Dashboard TTL; media availability changed outside API.
    try:
        driver.get(BASE)
        wait.until(
            lambda d: "Organizer scene" in d.find_element(By.TAG_NAME, "body").text
        )
        results["mp4_component"] = camera()
        assert results["mp4_component"]["src"].endswith("processed.mp4")
    finally:
        hidden.rename(playlist)
    time.sleep(5.2)
    driver.get(BASE)
    wait.until(lambda d: "Organizer scene" in d.find_element(By.TAG_NAME, "body").text)
    results["hls_component"] = camera()
    driver.save_screenshot(str(BUNDLE / "logs/processed-video.png"))
    driver.get(BASE + "/?page=coverage")
    wait.until(
        lambda d: (
            "47 камер · без внешних тайлов" in d.find_element(By.TAG_NAME, "body").text
        )
    )
    wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, "canvas.maplibregl-canvas"))
    scenarios = Select(
        driver.find_element(By.CSS_SELECTOR, "select[aria-label='Сценарий покрытия']")
    )
    options_count = len(scenarios.options)
    assert options_count >= 6
    scenarios.select_by_index(1)
    time.sleep(1)
    assert "MOCK" in driver.find_element(By.TAG_NAME, "body").text
    resources = driver.execute_script(
        "return performance.getEntriesByType('resource').map(e=>e.name)"
    )
    external = [
        url
        for url in resources
        if url.startswith(("http://", "https://")) and not url.startswith(BASE + "/")
    ]
    assert not external, external
    results["offline_coverage"] = {
        "cameras": 47,
        "scenario_options": options_count,
        "external_resource_requests": external,
        "non_loopback_proxy": "unreachable loopback port 9",
    }
    driver.save_screenshot(str(BUNDLE / "logs/offline-coverage.png"))
    driver.get("http://127.0.0.1:18765")
    wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, "canvas"))
    driver.save_screenshot(str(BUNDLE / "logs/coverage-standalone.png"))
    results["standalone_coverage"] = {"canvas": True}
    driver.get(BASE)
    wait.until(lambda d: "Organizer scene" in d.find_element(By.TAG_NAME, "body").text)
    click("Отчёты")
    click("Выйти")
    wait.until(lambda d: "Выход выполнен" in d.find_element(By.TAG_NAME, "body").text)
    assert (
        driver.execute_async_script(
            "const done=arguments[0];fetch('/media/drivehack-07/part000.ts').then(r=>done(r.status))"
        )
        == 401
    )
    results["authorization"] = {
        "http_only": True,
        "same_site": "Strict",
        "logout_revokes_segment_access": True,
        "wrong_origin_rejected": True,
        "unauthenticated_media_rejected": True,
    }
except Exception:
    driver.save_screenshot(str(BUNDLE / "logs/acceptance-failure.png"))
    (BUNDLE / "logs/acceptance-failure.txt").write_text(
        driver.find_element(By.TAG_NAME, "body").text
    )
    raise
finally:
    driver.quit()
# Real restart: preserve the database and reports, revoke in-memory sessions.
compose("restart")
for attempt in range(60):
    try:
        if api("/health")["status"] == "ok":
            break
    except OSError:
        time.sleep(0.5)
assert len(api("/api/v1/cameras")) == 10
assert api("/api/v1/reports/" + report["id"])["status"] == "completed"
assert api("/api/v1/cameras/drivehack-07/telemetry")["processed_frames"] == 60
assert http("/media/drivehack-07/processed.mp4")[0] == 401
results["restart"] = {
    "cameras": 10,
    "saved_report_completed": True,
    "telemetry_retained": True,
    "media_requires_new_login": True,
}
(BUNDLE / "logs/acceptance.json").write_text(
    json.dumps(results, indent=2, ensure_ascii=False)
)
print(json.dumps(results, indent=2, ensure_ascii=False))
