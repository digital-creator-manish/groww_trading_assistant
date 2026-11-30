"""Resilient semantic Playwright locator map for the Groww web dashboard.

All locators strictly use semantic Playwright APIs (get_by_role, get_by_text,
get_by_placeholder, get_by_test_id) so UI updates to generated CSS classes do
not break automation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Pattern

if TYPE_CHECKING:
    from playwright.sync_api import Locator, Page


GROWW_BASE_URL = "https://groww.in"
GROWW_DASHBOARD_URL = "https://groww.in/stocks/user/explore"


@dataclass(frozen=True)
class GrowwLocators:
    """Factory for semantic Playwright locators on Groww web."""

    # --- Session / Auth ---
    @staticmethod
    def login_button(page: Page) -> Locator:
        """Primary Login/Register button visible when logged out."""
        return page.get_by_role(
            "button", name=re.compile(r"login", re.IGNORECASE)
        ).first

    @staticmethod
    def logged_in_indicator(page: Page) -> Locator:
        """Semantic indicator only present when authenticated."""
        nav_pattern = re.compile(
            r"investments|holdings|orders|dashboard|watchlist|positions", re.IGNORECASE
        )
        profile_pattern = re.compile(r"profile|account|wallet", re.IGNORECASE)
        return (
            page.get_by_role("link", name=nav_pattern)
            .or_(page.get_by_role("tab", name=nav_pattern))
            .or_(page.get_by_role("button", name=profile_pattern))
            .or_(page.get_by_text(re.compile(r"^(holdings|orders|watchlist|investments)$", re.IGNORECASE)))
            .first
        )

    # --- Navigation & Search ---
    @staticmethod
    def search_trigger(page: Page) -> Locator:
        """Clickable search bar trigger in the Groww header."""
        pattern = re.compile(r"search\s+groww|what are you looking for", re.IGNORECASE)
        return (
            page.get_by_role("button", name=pattern)
            .or_(page.get_by_text(pattern))
            .or_(page.get_by_placeholder(pattern))
            .first
        )

    @staticmethod
    def search_input(page: Page) -> Locator:
        """Global stock/ETF search input (inline or inside search modal)."""
        pattern = re.compile(r"search|what are you looking for", re.IGNORECASE)
        return (
            page.get_by_placeholder(pattern)
            .or_(page.get_by_role("combobox", name=pattern))
            .or_(page.get_by_role("textbox", name=pattern))
            .or_(page.get_by_role("searchbox"))
            .or_(page.get_by_test_id("global-search-input"))
            .first
        )

    @staticmethod
    def recent_search_item(page: Page, symbol: str) -> Locator:
        """Matching item shown inside the open search dialog's recent searches."""
        exact_pattern: Pattern[str] = re.compile(rf"^{re.escape(symbol)}$", re.IGNORECASE)
        word_pattern: Pattern[str] = re.compile(rf"\b{re.escape(symbol)}\b", re.IGNORECASE)
        dialog = page.get_by_role("dialog").first
        return (
            page.get_by_role("option", name=exact_pattern)
            .or_(dialog.get_by_role("link", name=exact_pattern))
            .or_(dialog.get_by_text(exact_pattern))
            .or_(page.get_by_role("option", name=word_pattern))
            .or_(dialog.get_by_role("link", name=word_pattern))
            .first
        )

    @staticmethod
    def search_result_item(page: Page, symbol: str) -> Locator:
        """Best-matching search result option/link for a symbol (exact match preferred)."""
        exact_pattern: Pattern[str] = re.compile(rf"^{re.escape(symbol)}$", re.IGNORECASE)
        word_pattern: Pattern[str] = re.compile(rf"\b{re.escape(symbol)}\b", re.IGNORECASE)
        return (
            page.get_by_role("option", name=exact_pattern)
            .or_(page.get_by_role("link", name=exact_pattern))
            .or_(page.get_by_text(exact_pattern))
            .or_(page.get_by_role("option", name=word_pattern))
            .or_(page.get_by_role("link", name=word_pattern))
            .or_(page.get_by_text(word_pattern))
            .first
        )

    # --- Market Data ---
    @staticmethod
    def symbol_on_stock_page(page: Page, symbol: str) -> Locator:
        """Ticker symbol badge/text displayed on the loaded stock detail page."""
        return page.get_by_text(
            re.compile(rf"\b{re.escape(symbol)}\s*[·•|]\s*(?:NSE|BSE)\b", re.IGNORECASE)
        ).or_(page.get_by_text(re.compile(rf"^{re.escape(symbol)}$", re.IGNORECASE))).first

    @staticmethod
    def current_price_text(page: Page) -> Locator:
        """Visible Rupee price text on a stock detail page."""
        return page.get_by_text(re.compile(r"₹\s*[\d,]+(?:\.\d{1,2})?")).first

    # --- Order Ticket ---
    @staticmethod
    def buy_tab(page: Page) -> Locator:
        pattern = re.compile(r"^buy$", re.IGNORECASE)
        return (
            page.get_by_role("tab", name=pattern)
            .or_(page.get_by_role("button", name=pattern))
            .or_(page.get_by_text(pattern))
            .first
        )

    @staticmethod
    def sell_tab(page: Page) -> Locator:
        pattern = re.compile(r"^sell$", re.IGNORECASE)
        return (
            page.get_by_role("tab", name=pattern)
            .or_(page.get_by_role("button", name=pattern))
            .or_(page.get_by_text(pattern))
            .first
        )

    @staticmethod
    def delivery_tab(page: Page) -> Locator:
        pattern = re.compile(r"^delivery$", re.IGNORECASE)
        return (
            page.get_by_role("button", name=pattern)
            .or_(page.get_by_role("tab", name=pattern))
            .or_(page.get_by_text(pattern))
            .first
        )

    @staticmethod
    def intraday_tab(page: Page) -> Locator:
        pattern = re.compile(r"^intraday$", re.IGNORECASE)
        return (
            page.get_by_role("button", name=pattern)
            .or_(page.get_by_role("tab", name=pattern))
            .or_(page.get_by_text(pattern))
            .first
        )

    @staticmethod
    def quantity_input(page: Page) -> Locator:
        return (
            page.get_by_role("spinbutton", name=re.compile(r"qty|quantity|shares", re.IGNORECASE))
            .or_(page.get_by_label(re.compile(r"qty|quantity|shares", re.IGNORECASE)))
            .or_(page.get_by_placeholder(re.compile(r"qty|quantity|0", re.IGNORECASE)))
            .or_(page.get_by_test_id("qty-input"))
            .or_(page.get_by_role("spinbutton"))
            .or_(page.get_by_role("textbox"))
            .first
        )

    @staticmethod
    def market_price_active_indicator(page: Page) -> Locator:
        """Indicator showing the ticket is already set to 'At market'."""
        return page.get_by_text(re.compile(r"^at\s+market$", re.IGNORECASE)).first

    @staticmethod
    def price_limit_toggle(page: Page) -> Locator:
        """Groww 'Price Limit' / 'Limit' dropdown or toggle on the order ticket."""
        return (
            page.get_by_role("button", name=re.compile(r"limit", re.IGNORECASE))
            .or_(page.get_by_text(re.compile(r"^limit$", re.IGNORECASE)))
            .first
        )

    @staticmethod
    def order_type_market_button(page: Page) -> Locator:
        return (
            page.get_by_role("button", name=re.compile(r"^market$", re.IGNORECASE))
            .or_(page.get_by_role("radio", name=re.compile(r"^market$", re.IGNORECASE)))
            .or_(page.get_by_text(re.compile(r"^market$", re.IGNORECASE)))
            .first
        )

    @staticmethod
    def order_type_limit_button(page: Page) -> Locator:
        return (
            page.get_by_role("button", name=re.compile(r"^limit$", re.IGNORECASE))
            .or_(page.get_by_role("radio", name=re.compile(r"^limit$", re.IGNORECASE)))
            .or_(page.get_by_text(re.compile(r"^limit$", re.IGNORECASE)))
            .first
        )

    @staticmethod
    def limit_price_input(page: Page) -> Locator:
        return (
            page.get_by_role("spinbutton", name=re.compile(r"price|limit", re.IGNORECASE))
            .or_(page.get_by_label(re.compile(r"price|limit", re.IGNORECASE)))
            .or_(page.get_by_placeholder(re.compile(r"price|limit", re.IGNORECASE)))
            .or_(page.get_by_test_id("price-input"))
            .or_(page.get_by_role("spinbutton").or_(page.get_by_role("textbox")).nth(1))
            .first
        )

    @staticmethod
    def stop_loss_toggle(page: Page) -> Locator:
        return page.get_by_role(
            "checkbox", name=re.compile(r"stop\s*loss|sl", re.IGNORECASE)
        ).or_(
            page.get_by_role("switch", name=re.compile(r"stop\s*loss|sl", re.IGNORECASE))
        ).first

    @staticmethod
    def stop_loss_input(page: Page) -> Locator:
        return (
            page.get_by_role("spinbutton", name=re.compile(r"stop\s*loss|trigger\s*price|sl", re.IGNORECASE))
            .or_(page.get_by_placeholder(re.compile(r"stop\s*loss|trigger|sl", re.IGNORECASE)))
            .or_(page.get_by_test_id("stoploss-input"))
            .first
        )

    @staticmethod
    def review_order_button(page: Page) -> Locator:
        """Initial action button before final confirmation (if two-step) or primary BUY/SELL button."""
        return page.get_by_role(
            "button", name=re.compile(r"^(buy|sell|review\s+order)$", re.IGNORECASE)
        ).first

    @staticmethod
    def submit_order_button(page: Page, action: str | None = None) -> Locator:
        """Final order submission button."""
        if action and action.upper() == "BUY":
            pattern = re.compile(r"^(confirm\s+buy|place\s+order|submit\s+order|buy)$", re.IGNORECASE)
        elif action and action.upper() == "SELL":
            pattern = re.compile(r"^(confirm\s+sell|place\s+order|submit\s+order|sell)$", re.IGNORECASE)
        else:
            pattern = re.compile(
                r"^(confirm\s+(buy|sell|order)|place\s+order|submit\s+order|buy|sell)$",
                re.IGNORECASE,
            )
        return page.get_by_role("button", name=pattern).last

    # --- Post-Order Confirmation / Errors ---
    @staticmethod
    def order_confirmation_banner(page: Page) -> Locator:
        return (
            page.get_by_role("status")
            .filter(has_text=re.compile(r"order\s+(placed|received|successful|executed)", re.IGNORECASE))
            .or_(
                page.get_by_text(
                    re.compile(r"order\s+(placed|received|successful|executed)", re.IGNORECASE)
                )
            )
            .first
        )

    @staticmethod
    def order_error_banner(page: Page) -> Locator:
        return (
            page.get_by_role("alert")
            .or_(
                page.get_by_text(
                    re.compile(r"insufficient\s+funds|order\s+failed|rejected|error", re.IGNORECASE)
                )
            )
            .first
        )
