"""Enhetstester for Apple HIG UI-layoutvalidering, i18n-paritet, null duplikate HTML-ID-er og Zero-CDN."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import unittest

from app.i18n import UI_STRINGS
from app.validators import (
    ALLOWED_DOCK_TABS,
    ALLOWED_HOME_MODULES,
    ValidationError,
    get_default_ui_layout,
    validate_ui_layout_config,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class UiLayoutValidationTests(unittest.TestCase):
    def test_default_layout_contains_all_modules_and_tabs(self) -> None:
        d = get_default_ui_layout()
        self.assertEqual(d["version"], 1)
        self.assertEqual(tuple(m["id"] for m in d["modules"]), ALLOWED_HOME_MODULES)
        self.assertEqual(tuple(d["dock_tabs"]), ALLOWED_DOCK_TABS)
        self.assertTrue(d["auto_hide_disconnected_sources"])

    def test_custom_module_order_width_and_dock_subset(self) -> None:
        payload = {
            "modules": [
                {"id": "vu_meter", "enabled": True, "span": "full"},
                {"id": "now_playing", "enabled": True, "span": "half"},
                {"id": "family_hub", "enabled": True, "span": "half"},
            ],
            "dock_tabs": ["radio", "tv"],
            "auto_hide_disconnected_sources": False,
        }
        out = validate_ui_layout_config(payload, strict=True)
        self.assertEqual([m["id"] for m in out["modules"][:3]], ["vu_meter", "now_playing", "family_hub"])
        self.assertEqual(len(out["modules"]), len(ALLOWED_HOME_MODULES))
        self.assertEqual(out["modules"][1]["span"], "half")
        # 'listen' skal alltid ligge først slik at brukeren aldri mister Hjem-fanen
        self.assertEqual(out["dock_tabs"], ["listen", "radio", "tv"])
        self.assertFalse(out["auto_hide_disconnected_sources"])

    def test_all_disabled_modules_keeps_first_module_enabled(self) -> None:
        payload = {
            "modules": [{"id": mid, "enabled": False, "span": "full"} for mid in ALLOWED_HOME_MODULES],
            "dock_tabs": ["listen"],
        }
        out = validate_ui_layout_config(payload, strict=True)
        self.assertTrue(out["modules"][0]["enabled"])

    def test_strict_rejects_unknown_ids_and_invalid_types(self) -> None:
        with self.assertRaises(ValidationError):
            validate_ui_layout_config("not-a-dict", strict=True)
        with self.assertRaises(ValidationError):
            validate_ui_layout_config(
                {"modules": [{"id": "<script>alert(1)</script>", "enabled": True, "span": "full"}]},
                strict=True,
            )
        with self.assertRaises(ValidationError):
            validate_ui_layout_config(
                {"modules": [{"id": "now_playing", "enabled": True, "span": "triple"}]},
                strict=True,
            )
        with self.assertRaises(ValidationError):
            validate_ui_layout_config(
                {"modules": [{"id": "now_playing", "enabled": "yes", "span": "full"}]},
                strict=True,
            )
        with self.assertRaises(ValidationError):
            validate_ui_layout_config({"dock_tabs": ["listen", "evil_tab"]}, strict=True)
        with self.assertRaises(ValidationError):
            validate_ui_layout_config({"auto_hide_disconnected_sources": "true"}, strict=True)

    def test_non_strict_gracefully_recovers_corrupt_storage(self) -> None:
        recovered = validate_ui_layout_config(
            {
                "modules": [
                    {"id": "unknown_legacy_widget", "enabled": True},
                    {"id": "favorites", "enabled": True, "span": "invalid_span"},
                ],
                "dock_tabs": ["unknown_tab", "podcasts"],
            },
            strict=False,
        )
        self.assertEqual(recovered["modules"][0]["id"], "favorites")
        self.assertEqual(recovered["modules"][0]["span"], "full")
        self.assertEqual(recovered["dock_tabs"], ["listen", "podcasts"])


class StaticUiIntegrityAndParityTests(unittest.TestCase):
    def test_i18n_nb_and_en_have_100_percent_key_parity(self) -> None:
        nb_keys = set(UI_STRINGS["nb"].keys())
        en_keys = set(UI_STRINGS["en"].keys())
        self.assertEqual(nb_keys - en_keys, set())
        self.assertEqual(en_keys - nb_keys, set())

        js_text = (REPO_ROOT / "app" / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
        for key in ("cust_ui_title", "mod_now_playing", "mod_vu_meter", "tab_appearance", "tv_subtab_hud", "help_modal_title"):
            self.assertIn(f'"{key}":', js_text)

    def test_in_app_help_guide_is_wired_safe_and_bilingual(self) -> None:
        base_html = (REPO_ROOT / "app" / "templates" / "base.html").read_text(encoding="utf-8")
        index_html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        help_js = (REPO_ROOT / "app" / "static" / "js" / "help-guide.js").read_text(encoding="utf-8")

        self.assertIn("js/help-guide.js", base_html)
        self.assertIn('id="help-guide-modal"', index_html)
        self.assertIn('id="help-search-input"', index_html)
        self.assertIn('id="quick-open-help-btn"', index_html)
        self.assertNotIn(".innerHTML", help_js)
        self.assertIn("HELP_CHAPTERS", help_js)
        self.assertEqual(help_js.count("title_nb:"), help_js.count("title_en:"))
        self.assertEqual(help_js.count("summary_nb:"), help_js.count("summary_en:"))
        self.assertEqual(help_js.count("steps_nb:"), help_js.count("steps_en:"))

    def test_index_html_has_zero_duplicate_ids_zero_cdn_and_all_home_modules(self) -> None:
        html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        ids = [
            m.group(1)
            for m in re.finditer(r'\bid="([^"]+)"', html)
            if "{{" not in m.group(1)
        ]
        dupes = {k: v for k, v in Counter(ids).items() if v > 1}
        self.assertEqual(dupes, {}, f"Fant duplikate HTML-ID-er i index.html: {dupes}")

        found_modules = set(re.findall(r'\bdata-home-module="([^"]+)"', html))
        self.assertEqual(found_modules, set(ALLOWED_HOME_MODULES))

        lower_html = html.lower()
        for forbidden_cdn in ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com", "bootstrap"):
            self.assertNotIn(forbidden_cdn, lower_html)

        app_js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('querySelectorAll("[data-sound-tab]")', app_js)
        self.assertIn('id="open-studio-eq-btn"', html)
        self.assertIn('id="back-from-studio-eq-btn"', html)
        self.assertIn('id="fs-open-mood-btn"', html)
        self.assertIn('id="fs-open-eq-btn"', html)

        # Alle 5 autentiske temascener og signaturkomponenter skal finnes
        for required_id in (
            "theme-nordic-deck",
            "theme-spatial-stage",
            "theme-hifi-preamp-deck",
            "theme-roon-deck",
            "theme-bento-hub-deck",
            "spatial-floating-miniplayer",
            "roon-bottom-player-bar",
            "hifi-rotary-knob",
            "bento-temp-curve-svg",
        ):
            self.assertIn(f'id="{required_id}"', html)

        # Flytende «Spiller nå»-linje over bunnverktøylinjen skal være skjult når ingenting spiller
        css = (REPO_ROOT / "app" / "static" / "src" / "input.css").read_text(encoding="utf-8")
        self.assertIn("#spatial-floating-miniplayer.is-idle-miniplayer", css)
        self.assertIn('class="only-theme-spatial is-idle-miniplayer', html)
        self.assertIn('miniPlayerEl.classList.toggle("is-idle-miniplayer", !anyAudio)', app_js)

    def test_obsidian_tv_streaming_remote_has_clean_svg_ui_and_drawers(self) -> None:
        html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "app" / "static" / "src" / "input.css").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")

        for required_id in (
            "tv-streaming-remote-card",
            "tv-streaming-remote-deck",
            "tv-streaming-open-remote-banner",
            "tv-streaming-open-modal-btn",
            "tv-pad-pane-touchpad",
            "tv-pad-pane-dpad",
            "tv-stream-touchpad",
            "tv-stream-scroll-strip",
            "tv-stream-touch-cursor",
            "tv-stream-toggle-kbd-btn",
            "tv-stream-toggle-av-btn",
            "tv-stream-drawer-kbd",
            "tv-stream-drawer-av",
            "tv-stream-open-device-login-btn",
            "tv-device-login-modal",
        ):
            self.assertIn(f'id="{required_id}"', html)

        # Sikre at fjernkontrollen er en låst fullskjerm-modal utenfor <main> uten OS-emojier eller stiplet ramme
        main_end = html.index("</main>")
        remote_start = html.index('id="tv-streaming-remote-card"')
        remote_end = html.index('id="tv-device-login-modal"')
        self.assertGreater(remote_start, main_end)
        remote_block = html[remote_start:remote_end]
        self.assertIn("fixed inset-0", remote_block)
        self.assertIn("h-[100dvh]", remote_block)
        self.assertNotIn("border-dashed", remote_block)
        for noisy_emoji in ("⬆️", "⬇️", "↩️", "⏯", "🖱️", "📱", "🏠", "👁️", "🕯️", "💥", "⚖️"):
            self.assertNotIn(noisy_emoji, remote_block)

        self.assertIn("tv-stream-remote-open", css)
        self.assertIn("overscroll-behavior: none", css)
        self.assertIn("openFullscreenTvTouchpad", app_js)
        self.assertIn("{ passive: false }", app_js)

    def test_10foot_tv_interface_clean_poster_wall_spotlight_and_60fps_hooks(self) -> None:
        html = (REPO_ROOT / "app" / "templates" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "app" / "static" / "src" / "input.css").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
        tv_js = (REPO_ROOT / "app" / "static" / "js" / "tv-remote.js").read_text(encoding="utf-8")

        for required_id in (
            "tv-main-section",
            "tv-top-bar",
            "movies-cinema-prefs-menu",
            "movies-genre-bar-wrap",
            "movies-genre-bar",
            "movies-spotlight-bar",
            "movies-spotlight-title",
            "movies-catalog-grid",
            "movies-series-drawer",
            "movies-series-episodes-list",
            "movies-series-drawer-back-btn",
            "movie-detail-modal",
            "movie-detail-director",
            "movie-detail-audio-select",
            "movie-detail-sub-select",
            "movie-detail-play-tv-btn",
            "movie-detail-play-web-btn",
            "movie-detail-back-btn",
            "audiobook-detail-modal",
            "ab-modal-hero-desc",
            "ab-modal-resume-btn",
            "ab-modal-primary-back-btn",
        ):
            self.assertIn(f'id="{required_id}"', html)

        # Sikre at strømmeflisene ikke viser rå domene-URL-er og at filmseksjonen er fri for rotete OS-emojier
        sub_start = html.index('id="tv-subpanel-movies"')
        sub_end = html.index('id="tv-subpanel-cast"')
        movies_sub = html[sub_start:sub_end]
        for raw_domain in ("tv.nrk.no", "primevideo.com", "disneyplus.com", "tv.apple.com"):
            self.assertNotIn(raw_domain, movies_sub)
        for noisy_emoji in ("🕯️", "💥", "💿", "📺", "📱", "💾", "🌐", "🎬", "🔄", "📁"):
            self.assertNotIn(noisy_emoji, movies_sub)

        self.assertIn("content-visibility: auto", css)
        self.assertIn("lastRenderedMoviesCatalogSig", app_js)
        self.assertIn("updateMoviesSpotlight", app_js)
        self.assertIn("openMovieDetailModal", app_js)
        self.assertIn("openCollectionDrawer", app_js)
        self.assertIn("closeSeriesOrCollectionDrawer", app_js)
        self.assertIn("extractCanonicalMovieGenres", app_js)
        self.assertIn("renderMoviesGenreBar", app_js)
        self.assertIn('"movies-series-drawer"', tv_js)
        self.assertIn("flushCoalescedTvStreamingMove", app_js)
        self.assertIn("tryFindNextInUniformGrid", tv_js)
        self.assertIn("pickAlignedTargetInUniformGridEdge", tv_js)
        self.assertIn('gridId === "ab-continue-grid"', tv_js)
        self.assertIn('gridId === "movies-continue-grid"', tv_js)


if __name__ == "__main__":
    unittest.main()
