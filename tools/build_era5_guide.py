"""从在线手册的 A4 打印样式更新 PDF。只在改手册时需要 Playwright 和 Chromium。"""
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> None:
    source = Path(__file__).resolve().parents[1] / "web" / "era5-guide.html"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale="zh-CN")
        page.emulate_media(media="print")
        page.goto(source.as_uri())
        page.evaluate("document.fonts.ready")
        # 字体回退会改变行高。避免用溢出的版本覆盖已经核对过的 PDF。
        overflow = page.locator(".sheet").evaluate_all(
            "pages => pages.filter(p => p.offsetHeight > 297 * 96 / 25.4).map(p => p.id)"
        )
        if overflow:
            raise ValueError(f"章节超出 A4 页面，请检查中文字体和排版：{overflow}")
        page.pdf(path=source.with_suffix(".pdf"), print_background=True,
                 prefer_css_page_size=True, tagged=True, outline=True)
        browser.close()


if __name__ == "__main__":
    main()
