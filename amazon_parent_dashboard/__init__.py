"""Unofficial client for https://parents.amazon.com (Amazon Kids Parent Dashboard).

Built from a browser HAR capture. Endpoints confirmed by the HAR:

    POST /ajax/set-offscreen-time      pause / resume devices
    PUT  /ajax/set-bonus-time          bonus time
    GET  /ajax/get-adjusted-time-limits?childDirectedId=abc123...

"""

import json
import re
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Union
from urllib.parse import urlencode

import pytz
import requests

import config

BASE_URL = "https://parents.amazon.com"
AMAZON_LOGIN_URL = "https://www.amazon.com/ap/signin?" + urlencode(
    {
        "openid.pape.max_auth_age": "3601",
        "openid.return_to": BASE_URL + "/?ref_=ldp_pd_intro_0_0_1",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.assoc_handle": "amzn_parentdashboard_desktop_na",
        "openid.mode": "checkid_setup",
        "language": "en_US",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.ns": "http://specs.openid.net/auth/2.0",
    }
)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:162.0) "
    "Gecko/20100101 Firefox/162.0"
)

# Best-effort guesses for where the page embeds the CSRF token. Unverified.
_CSRF_PATTERNS = [
    re.compile(r'"csrfToken"\s*:\s*"([^"]+)"'),
    re.compile(r'"x-amzn-csrf"\s*:\s*"([^"]+)"', re.I),
    re.compile(
        r'<meta[^>]+name=["\']x-amzn-csrf["\'][^>]+content=["\']([^"\']+)', re.I
    ),
    re.compile(r'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)', re.I),
    re.compile(r"ft-panda-csrf-token=([^;\s,]+)", re.I),
]


class ParentDashboardError(Exception):
    pass


class AuthError(ParentDashboardError):
    pass


def _parse_cookies(raw: Union[str, Dict[str, str]]) -> Dict[str, str]:
    if isinstance(raw, dict):
        return raw
    raw = raw.strip()
    if raw.startswith("{"):
        return json.loads(raw)
    cookies = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            cookies[k.strip()] = v.strip()
    return cookies


class ParentDashboard:
    def __init__(
            self,
            get_cookies: Optional[Callable] = None,
            save_cookies: Optional[Callable[[dict], None]] = None,
            time_zone: str = "America/New_York",
            debug=False,
            csrf_token: Optional[str] = None,
            username: Optional[str] = None,
            password: Optional[str] = None,
    ):
        """
        :param get_cookies: function to retrieve logged-in amazon.com cookies.
        :param save_cookies: function to save logged-in amazon.com cookies to where ever they are stored.
        :param time_zone: IANA zone sent with bonus-time requests.
        :param csrf_token: optional x-amzn-csrf value copied from an authenticated browser session.
        :param username: optional Amazon account username; used for browser login if cookies are missing or expired.
        :param password: optional Amazon account password; used for browser login if cookies are missing or expired.
        """
        if (username is None) != (password is None):
            raise ValueError("username and password must be provided together")
        if username is not None and (not username or not password):
            raise ValueError("username and password must not be empty")

        self.debug = debug
        self._get_cookies = get_cookies
        self._save_cookies = save_cookies
        self._username = username
        self._password = password

        raw = get_cookies() if get_cookies is not None else None
        if not raw and username is None:
            raise AuthError("No cookies or Amazon username/password.")

        self._session = requests.Session()
        self._session.headers.update(
            {
                "user-agent": USER_AGENT,
                "accept": "application/json, text/plain, */*",
                "accept-language": "en-US,en;q=0.9",
                "origin": BASE_URL,
                "referer": BASE_URL + "/",
            }
        )
        if raw:
            self._session.cookies.update(_parse_cookies(raw))

        self._csrf = None
        if raw and csrf_token:
            self._set_csrf(csrf_token)
        elif raw and self._session.cookies.get("ft-panda-csrf-token"):
            self._csrf = self._session.cookies.get("ft-panda-csrf-token")
        elif raw:
            try:
                self._refresh_csrf()
            except AuthError:
                if username is None:
                    raise
                self._login_with_browser()
        else:
            self._login_with_browser()
            if not self._csrf:
                self._refresh_csrf()

        self._children: Dict[str, str] = {}
        self._time_zone = time_zone

    def print(self, *a, **k):
        if self.debug:
            print(*a, **k)

    def _set_csrf(self, csrf_token: str) -> None:
        self._csrf = csrf_token
        self._session.cookies.set("ft-panda-csrf-token", csrf_token)

    def _save_cookie_changes(self, previous_cookies: Dict[str, str]) -> bool:
        current_cookies = self._session.cookies.get_dict()
        if current_cookies == previous_cookies:
            return False
        if self._save_cookies is not None:
            self._save_cookies(current_cookies)
        return True

    def _login_with_browser(self) -> None:
        username = self._username
        password = self._password
        if username is None or password is None:
            raise AuthError("Browser login requires both username and password.")

        try:
            from playwright.sync_api import \
                TimeoutError as PlaywrightTimeoutError  # pyright: ignore[reportMissingImports]
            from playwright.sync_api import sync_playwright  # pyright: ignore[reportMissingImports]
        except ImportError as exc:
            raise AuthError(
                "Browser login requires the optional Playwright dependency. "
                "Install amazon-parent-dashboard[browser] and run "
                "'playwright install chromium'."
            ) from exc

        previous_cookies = self._session.cookies.get_dict()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=False)
                try:
                    context = browser.new_context()
                    page = context.new_page()
                    page.goto(AMAZON_LOGIN_URL, wait_until="domcontentloaded")

                    visible_auth_field = page.locator(
                        "input#ap_email:visible, input[name='email']:visible, "
                        "input[type='email']:visible, input#ap_password:visible, "
                        "input[name='password']:visible, input[type='password']:visible"
                    ).first
                    try:
                        visible_auth_field.wait_for(
                            state="visible",
                            timeout=120000,
                        )
                    except PlaywrightTimeoutError as exc:
                        sign_in_page = page.url.split("?", 1)[0]
                        raise AuthError(
                            "Amazon did not present a recognizable email or "
                            "password field. Check the visible browser for a "
                            "security prompt or an updated sign-in page. "
                            f"Current page: {sign_in_page}"
                        ) from exc

                    email_input = page.locator(
                        "input#ap_email, input[name='email'], input[type='email']"
                    ).first
                    if email_input.count() and email_input.is_visible():
                        email_input.fill(username)

                    password_input = page.locator(
                        "input#ap_password, input[name='password'], "
                        "input[type='password']"
                    ).first
                    if not password_input.count() or not password_input.is_visible():
                        continue_button = page.locator(
                            "input#continue, button#continue, "
                            "input[type='submit'], button[type='submit']"
                        ).first
                        if not continue_button.count():
                            raise AuthError(
                                "Amazon's sign-in page did not show an email "
                                "continue control."
                            )
                        continue_button.click()
                        password_input.wait_for(state="visible", timeout=120000)

                    password_input.fill(password)
                    submit_button = page.locator(
                        "input#signInSubmit, button#signInSubmit, "
                        "input[type='submit'], button[type='submit']"
                    ).first
                    if submit_button.count() and submit_button.is_visible():
                        submit_button.click()
                    else:
                        password_input.press("Enter")

                    page.wait_for_url(
                        lambda url: url.startswith(BASE_URL),
                        timeout=120000,
                    )
                    page.goto(BASE_URL + "/", wait_until="domcontentloaded")
                    if "signin" in page.url.lower():
                        raise AuthError(
                            "Amazon did not complete sign-in. Check the visible "
                            "browser for a login error or challenge."
                        )

                    for cookie in context.cookies():
                        domain = cookie["domain"].lstrip(".")
                        if domain == "amazon.com" or domain.endswith(".amazon.com"):
                            self._session.cookies.set(
                                cookie["name"],
                                cookie["value"],
                                domain=cookie["domain"],
                                path=cookie["path"],
                            )
                finally:
                    browser.close()
        except PlaywrightTimeoutError as exc:
            raise AuthError(
                "Amazon did not finish the sign-in flow. Complete any MFA or "
                "CAPTCHA challenge in the visible browser and retry."
            ) from exc

        self._csrf = self._session.cookies.get("ft-panda-csrf-token")
        self._save_cookie_changes(previous_cookies)
        if not self._csrf:
            self._refresh_csrf()

    # ------------------------------------------------------------------ http

    def discover_child_directed_ids(self) -> Dict[str, str]:
        """Discover child names and directed IDs from the dashboard HTML."""

        response = self._request(
            method="get",
            path=f"/",
        )
        response.raise_for_status()

        if "signin" in response.url.lower():
            raise AuthError("Cookies are expired or invalid.")

        # Extract the JSON string passed to JSON.parse(...).
        match = re.search(
            r"window\.__PREFETCHED_HOUSEHOLD\s*=\s*"
            r"JSON\.parse\('((?:\\.|[^'\\])*)'\)\s*;",
            response.text,
        )

        if not match:
            self.print("resp.text = ", response.text)
            raise ParentDashboardError(
                "Could not find __PREFETCHED_HOUSEHOLD in the dashboard HTML."
                + response.text
            )

        # The JavaScript string contains escaped JSON. Decode the string
        # before parsing the resulting JSON object.
        household_json = json.loads(f'"{match.group(1)}"')
        household = json.loads(household_json)

        children = {
            member["firstName"]: member["directedId"]
            for member in household.get("members", [])
            if member.get("role") == "CHILD"
               and member.get("firstName")
               and member.get("directedId")
        }

        if not children:
            raise ParentDashboardError("No children were found in the household data.")

        self._children = children
        return children

    def _refresh_csrf(self) -> None:
        self.print("refreshing csrf...")
        previous_cookies = self._session.cookies.get_dict()
        resp = self._session.get(BASE_URL + "/", allow_redirects=False)
        self.print('resp.url=', resp.url)
        self.print('resp.status_code=', getattr(resp, "status_code", None))
        self.print('resp.reason=', getattr(resp, "reason", None))
        self.print('resp.cookies.keys()=', getattr(resp.cookies, "keys", lambda: [])())
        location = getattr(resp, "headers", {}).get("Location", "")
        if "signin" in resp.url.lower() or "signin" in location.lower():
            self.print("CSRF refresh redirected to sign-in.")
            safe_url = (resp.url if "signin" in resp.url.lower() else location).split("?", 1)[0]
            raise AuthError(
                "Cookies are expired or invalid (redirected to sign-in). "
                f"resp.code={resp.status_code}, resp.url={safe_url}"
            )

        for cookie_name in ("ft-panda-csrf-token", "x-amzn-csrf"):
            csrf_token = resp.cookies.get(cookie_name)
            if csrf_token:
                self._set_csrf(csrf_token)
                self._save_cookie_changes(previous_cookies)
                return

        for pattern in _CSRF_PATTERNS:
            m = pattern.search(str(resp.headers))
            if m:
                self._set_csrf(m.group(1))
                self._save_cookie_changes(previous_cookies)
                return

            m2 = pattern.search(resp.text)
            if m2:
                self._set_csrf(m2.group(1))
                self._save_cookie_changes(previous_cookies)
                return
        self.print(
            "CSRF token not found in homepage response:",
            resp.status_code,
            resp.headers.get("Content-Type", "unknown content type"),
        )

        if re.search(r"\bsign\s*in\b", resp.text, re.I):
            raise AuthError(
                "Amazon returned the signed-out Parent Dashboard page. "
                "Refresh the Amazon cookies before retrying."
            )

        self._save_cookie_changes(previous_cookies)
        raise AuthError(
            "Couldn't find the CSRF token in the home page. Refresh the "
            "Amazon cookies or pass "
            "csrf_token=... using the value of the 'x-amzn-csrf' request "
            "header from your browser."
        )

    def _request(
            self, method: str, path: str, *, params=None, body=None, _retry: bool = True
    ) -> requests.Response:

        last_cookies = self._session.cookies.get_dict()
        headers = {"x-amzn-csrf": self._csrf}
        if path.startswith("/ajax/"):
            headers.update(
                {
                    "sec-fetch-dest": "empty",
                    "sec-fetch-mode": "cors",
                    "sec-fetch-site": "same-origin",
                }
            )
        if body is not None:
            headers["content-type"] = "application/json;charset=utf-8"

        resp = self._session.request(
            method,
            BASE_URL + path,
            params=params,
            json=body,
            headers=headers,
        )

        if "signin" in resp.url.lower():
            if self._username is not None and _retry:
                self._login_with_browser()
                return self._request(
                    method, path, params=params, body=body, _retry=False
                )
            raise AuthError("Cookies are expired or invalid (redirected to sign-in).")

        response_cookies_changed = self._save_cookie_changes(last_cookies)

        if resp.status_code in (401, 403) and _retry:
            previous_csrf = self._csrf
            if response_cookies_changed:
                csrf_cookie = self._session.cookies.get(
                    "ft-panda-csrf-token"
                ) or self._session.cookies.get("x-amzn-csrf")
                if csrf_cookie and csrf_cookie != previous_csrf:
                    self._set_csrf(csrf_cookie)
                return self._request(
                    method, path, params=params, body=body, _retry=False
                )

            previous_cookies = self._session.cookies.get_dict()
            try:
                self._refresh_csrf()
            except AuthError as exc:
                if self._username is not None:
                    self._login_with_browser()
                    return self._request(
                        method, path, params=params, body=body, _retry=False
                    )
                if self._session.cookies.get_dict() != previous_cookies:
                    return self._request(
                        method, path, params=params, body=body, _retry=False
                    )
                raise AuthError(
                    f"{method} {path} -> {resp.status_code}; "
                    f"CSRF refresh failed: {exc}; response: {resp.text[:200]}"
                ) from exc
            if (
                    self._csrf != previous_csrf
                    or self._session.cookies.get_dict() != previous_cookies
            ):
                return self._request(
                    method, path, params=params, body=body, _retry=False
                )
        if not resp.ok:
            raise ParentDashboardError(
                f"{method} {path} -> {resp.status_code}: {resp.text[:200]}"
            )
        return resp

    # -------------------------------------------------------------- children

    def _load_children(self) -> Dict[str, str]:
        """Return child names mapped to their Amazon directed IDs."""
        if not self._children:
            self.discover_child_directed_ids()
        return self._children

    def _child_id(self, child_name: str) -> str:
        children = self._load_children()
        for name, directed_id in children.items():
            if name.lower() == child_name.lower():
                return directed_id
        raise KeyError(f"Unknown child {child_name!r}; known: {list(children)}")

    # ------------------------------------------------------------ public API

    def get_children(self) -> List[str]:
        """
        Return the names of the children
        :return:
        """
        return list(self._load_children())

    def add_bonus_time(self, child_name: str, minutes: int) -> bool:
        """
        Add bonus time to the child

        Note: the endpoint is "set-bonus-time" and the UI row is labelled
        "update bonus time", so this may SET the bonus to `minutes` rather
        than add to an existing bonus. Verify by calling it twice.
        :param child_name:
        :param minutes:
        :return: bool response.ok
        """
        self.print('add_bonus_time', child_name, minutes)
        if not self._csrf:
            self._refresh_csrf()

        if minutes <= 0:
            raise ValueError("minutes must be positive")

        resp = self._request(
            "PUT",
            "/ajax/set-bonus-time",
            body={
                "childDirectedId": self._child_id(child_name),
                "currentTime": datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S.%f"
                )[:-3]
                               + "Z",
                "currentTimeZone": self._time_zone,
                "bonusTimeConfigurationType": "Duration",
                "bonusTimeDurationInMinutes": int(minutes),
            },
        )
        return resp.ok

    def get_time_limits(self, child_name: str) -> dict:
        """Raw JSON from /ajax/get-adjusted-time-limits (shape not in the HAR)."""
        resp = self._request(
            "GET",
            "/ajax/get-adjusted-time-limits",
            params={"childDirectedId": self._child_id(child_name)},
        )
        return resp.json()

    def get_max_screentime(self, child_name: str) -> Optional[int]:
        """
        Get today's screentime limit in minutes, or None if the child has no
        time limit enabled for today.

        Response shape (confirmed from a capture): {"periodConfigurations":
        [{"type": "DayOfWeek", "name": "Monday", "enabled": bool,
        "timeLimits": {"contentTimeLimitsEnabled": bool,
        "contentTimeLimits": {...}}, ...}, ...]}
        :param child_name:
        :return:
        """
        data = self.get_time_limits(child_name)
        weekday = [
            "Monday",
            "Tuesday",
            "Wednesday",
            "Thursday",
            "Friday",
            "Saturday",
            "Sunday",
        ][datetime.now(pytz.timezone(self._time_zone)).weekday()]
        day = next(
            (
                p
                for p in data.get("periodConfigurations", [])
                if p.get("type") == "DayOfWeek" and p.get("name") == weekday
            ),
            None,
        )
        if day is None:
            raise ParentDashboardError(f"No {weekday} entry in time-limit response")
        limits = day.get("timeLimits", {})
        if not day.get("enabled") or not limits.get("contentTimeLimitsEnabled"):
            return None
        content_time_limits = limits.get("contentTimeLimits", {})
        total_minutes = content_time_limits.get("ALL")
        if not isinstance(total_minutes, int) or isinstance(total_minutes, bool):
            raise ParentDashboardError(
                "Enabled content time limits are missing an integer 'ALL' value: "
                f"{content_time_limits!r}"
            )
        return total_minutes

    def pause_devices(self, child_name: str, minutes: int) -> None:
        """
        Pause/lock the devices for the child

        The HAR only shows 60 minutes (the UI picks from a dropdown); other
        durations are untested.
        :param child_name:
        :param minutes:
        :return:
        """
        if minutes <= 0:
            raise ValueError("minutes must be positive")
        self._request(
            "POST",
            "/ajax/set-offscreen-time",
            body={
                "directedIds": [self._child_id(child_name)],
                "expirationTimeInSeconds": int(minutes) * 60,
            },
        )

    def resume_devices(self, child_name: str):
        """
        Resume/unlock the devices for the child
        :param child_name:
        :return:
        """
        self._request(
            "POST",
            "/ajax/set-offscreen-time",
            body={
                "directedIds": [self._child_id(child_name)],
                "expirationTimeInSeconds": -1,
            },
        )


if __name__ == "__main__":
    import os

    COOKIE_FILE_PATH = 'cookies.json'


    def get_cookies():
        if not os.path.exists(COOKIE_FILE_PATH):
            print('getting cookies')
            the_cookies = _parse_cookies(config.cookie_string)
            return the_cookies
        else:
            return json.load(open(COOKIE_FILE_PATH))


    def save_cookies(new_cookies):
        print('saveing cookies', new_cookies.keys())
        the_cookies = get_cookies()
        the_cookies.update(new_cookies)
        json.dump(the_cookies, open(COOKIE_FILE_PATH, 'w'), indent=2)


    pd = ParentDashboard(
        get_cookies=get_cookies,
        save_cookies=save_cookies,
        debug=True,
        username=config.AMAZON_USERNAME,
        password=config.AMAZON_PASSWORD,
    )

    all_chidren = pd.get_children()
    print("all_children:", all_chidren)

    child_name = config.child_name
    max_time = pd.get_max_screentime(child_name)
    print(f"Max time for {child_name} is {max_time}")

    is_success = pd.add_bonus_time(child_name, 1)
    print(
        f'{"successfully" if is_success else "failed"} added bonus time to {child_name}'
    )

    max_time = pd.get_max_screentime(child_name)
    print(f"Max time for {child_name} is {max_time}")
