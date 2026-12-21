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

import pytz
import requests

import config

BASE_URL = "https://parents.amazon.com"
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
            get_cookies: Callable,
            save_cookies: Callable[[dict], None],
            time_zone: str = "America/New_York",
            debug=False,
    ):
        """
        :param get_cookies: function to retrieve logged-in amazon.com cookies.
        :param save_cookies: function to save logged-in amazon.com cookies to where ever they are stored.
        :param time_zone: IANA zone sent with bonus-time requests.
        """
        self.debug = debug
        self._get_cookies = get_cookies
        self._save_cookies = save_cookies

        raw = get_cookies()
        if not raw:
            raise AuthError("No cookies.")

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
        self._session.cookies.update(_parse_cookies(raw))
        self._csrf = self._session.cookies.get("ft-panda-csrf-token", None)
        if self._csrf:
            self._set_csrf(self._csrf)
        else:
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
        self._save_cookies(current_cookies)
        return True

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
        resp = self._session.get(BASE_URL + "/")
        if "signin" in resp.url.lower():
            self.print("CSRF refresh redirected to sign-in.")
            safe_url = resp.url.split("?", 1)[0]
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

    def get_cookies():
        global the_cookies
        the_cookies = _parse_cookies(config.cookie_string)
        return the_cookies


    def save_cookies(cookies):
        global the_cookies
        the_cookies.update(cookies)
        persist_cookies = getattr(config, "save_cookies", None)
        if callable(persist_cookies):
            persist_cookies(dict(the_cookies))


    pd = ParentDashboard(
        get_cookies=get_cookies,
        save_cookies=save_cookies,
        debug=True,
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
