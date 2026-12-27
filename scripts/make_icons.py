"""Draw the app's PNG icons from the K mark. Run once after changing assets/icon.svg.

    pip install -r requirements-dev.txt && python -m playwright install chromium
    python scripts/make_icons.py
"""
import pathlib
import shutil

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
MARK = ROOT / "assets" / "icon.svg"
OUT = ROOT / "web" / "icons"
# name: (pixels, full bleed). Phones cut their own shape out of a maskable or Apple icon, so those
# are drawn without the rounded corners; the K sits well inside the safe middle either way.
ICONS = {
    "icon-192.png": (192, False),
    "icon-512.png": (512, False),
    "icon-maskable-512.png": (512, True),
    "apple-touch-icon.png": (180, True),
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(MARK, OUT / "icon.svg")  # the server and the container only carry web/
    mark = MARK.read_text(encoding="utf-8")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        for name, (size, full_bleed) in ICONS.items():
            svg = mark.replace(' rx="14"', "") if full_bleed else mark
            page.set_viewport_size({"width": size, "height": size})
            page.set_content(f"<style>body{{margin:0}}svg{{display:block;width:{size}px;height:{size}px}}</style>{svg}")
            page.screenshot(path=OUT / name, omit_background=True)
            print(f"wrote {name}")
        browser.close()


if __name__ == "__main__":
    main()
