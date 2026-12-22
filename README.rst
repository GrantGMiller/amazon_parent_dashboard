Amazon Kids Parent Dashboard Client
====================================

Overview
--------

This module provides an unofficial Python client for the Amazon Kids Parent
Dashboard at https://parents.amazon.com.

It was developed from browser network captures and uses Parent Dashboard
endpoints that are not documented as a public API. Amazon may change these
endpoints, request formats, authentication requirements, or response formats
at any time.

The client currently supports:

* Retrieve the children names.
* Reading a child's time-limit configuration.
* Getting the current day's maximum screen-time limit.
* Adding bonus time for a child.
* Pausing and resuming a child's devices.

Authentication can use cookies from an already authenticated Amazon session
or username/password credentials. When credentials are provided and cookies
are missing or expired, the client opens a visible Chromium browser, fills in
the login form, and waits for Amazon to return to the Parent Dashboard. Complete
any MFA or CAPTCHA challenge in that browser window. Amazon may change its
login flow or block automated sign-in.

Requirements/Dependencies
-------------------------

* Python 3.8 or newer.
* ``requests``
* ``pytz``
* Optional browser login: ``playwright`` and Chromium (see Authentication).


Authentication
--------------

The constructor takes a ``get_cookies`` callback and a ``save_cookies``
callback. The first returns cookies in one of these formats:

#. A Python dictionary mapping cookie names to cookie values.
#. A JSON string representing that dictionary.
#. A cookie-header string containing semicolon-separated ``name=value`` pairs.

For example, callbacks can read and update a cookie dictionary::

    from amazon_parent_dashboard import ParentDashboard

    cookies = {
        "session-id": "YOUR_SESSION_ID",
        "session-token": "YOUR_SESSION_TOKEN",
        # Add the other cookies required by your current session.
    }

    def get_cookies():
        return cookies

    def save_cookies(updated_cookies):
        cookies.update(updated_cookies)

    dashboard = ParentDashboard(
        get_cookies=get_cookies,
        save_cookies=save_cookies,
    )

The example cookie names above are illustrative. Copy the required cookie
pairs from your own authenticated browser session; the exact set may vary.

If automatic token retrieval fails despite valid login cookies, you can pass
the current ``x-amzn-csrf`` request-header value from your browser when
constructing the client::

    dashboard = ParentDashboard(
        get_cookies=get_cookies,
        save_cookies=save_cookies,
        csrf_token="YOUR_X_AMZN_CSRF_VALUE",
    )

To let the client sign in when cookies are unavailable or expired, install the
optional browser dependency and its Chromium browser::

    pip install "amazon-parent-dashboard[browser]"
    playwright install chromium

Then pass credentials to the constructor::

    dashboard = ParentDashboard(
        username="your-amazon-email",
        password="your-amazon-password",
    )

The login browser is visible so you can complete MFA or CAPTCHA. The client
does not save your username or password. To persist refreshed login cookies,
provide a ``save_cookies`` callback as described above.

**Keep cookies secret.** Treat them like passwords: do not
commit them to source control, include them in bug reports, or print them in
logs. Use environment variables or a secrets manager and restrict access to
the server account running the client.


Basic usage
-----------

Get configured child names::

    print(dashboard.get_children())

Read the raw time-limit response for a child::

    limits = dashboard.get_time_limits("Toby Flenderson")
    print(limits)

Get the current day's screen-time limit in minutes::

    max_minutes = dashboard.get_max_screentime("Dwight Schrute")
    if max_minutes is None:
        print("No enabled screen-time limit was found for today.")
    else:
        print(f"Today's limit: {max_minutes} minutes")

``get_max_screentime`` uses the configured time zone to choose the current
weekday. It returns ``None`` when the day's schedule or content-time limits
are disabled. Otherwise it expects the response to contain an integer value
under ``timeLimits.contentTimeLimits.ALL`` for the matching day.

Set bonus time::

    dashboard.add_bonus_time("Stanley Hudson", 15)

The current implementation sends a ``PUT`` request to
``/ajax/set-bonus-time`` with a duration of 15 minutes. **Despite the method
name, it is not yet confirmed whether the endpoint adds 15 minutes to an
existing bonus or sets the bonus duration to 15 minutes.** Verify this behavior
carefully in the Parent Dashboard before relying on repeated calls. Do not
assume calling it twice safely adds twice as much time.

Pause devices for a child for 60 minutes::

    dashboard.pause_devices("Andy Bernard", 60)

Resume devices for a child::

    dashboard.resume_devices("Lizzard King")



Time zone
---------

The constructor defaults to ``America/New_York``::

    dashboard = ParentDashboard(
        get_cookies=get_cookies,
        save_cookies=save_cookies,
        time_zone="America/New_York",
    )

The time zone is sent with bonus-time requests and is also used to determine
the weekday in ``get_max_screentime``. Use an appropriate IANA time-zone name
for your household.

Constructor reference
---------------------

``ParentDashboard(get_cookies=None, save_cookies=None,
time_zone="America/New_York", debug=False, csrf_token=None, username=None,
password=None)``

``get_cookies``
    Optional callback returning a cookie dictionary, JSON string, or
    semicolon-separated cookie-header string.

``save_cookies``
    Optional callback for persisting cookies received from successful requests.

``time_zone``
    IANA time-zone string used for bonus-time requests and weekday selection.

``csrf_token``
    Optional ``x-amzn-csrf`` request-header value copied from an authenticated
    browser session. When omitted, the client tries to read
    ``ft-panda-csrf-token`` from cookies or refresh it from the dashboard.

``username`` and ``password``
    Optional Amazon credentials. Provide both to allow a visible browser-based
    login when cookies are missing, expired, or rejected. Install the
    ``browser`` extra and Chromium first. MFA or CAPTCHA must be completed
    manually in the browser window.


Public methods
--------------

``get_children()``
    Return the configured child names as a list. This does not discover
    children from Amazon; it returns the names supplied in ``children``.

``get_time_limits(child_name)``
    Return the raw JSON response from the adjusted-time-limits endpoint.

``get_max_screentime(child_name)``
    Return today's enabled ``ALL`` content-time limit in minutes, or ``None``
    when the relevant limits are disabled. Raises ``ParentDashboardError`` if
    the expected response structure is missing.

``add_bonus_time(child_name, minutes)``
    Send a bonus-time configuration request. ``minutes`` must be positive.
    Whether the endpoint adds to or replaces the current bonus has not been
    confirmed.

``pause_devices(child_name, minutes)``
    Request that the child's devices be paused for the requested number of
    minutes. ``minutes`` must be positive.

``resume_devices(child_name)``
    Request that the child's devices be resumed.

Exceptions
----------

``ParentDashboardError``
    Base exception for client errors, unexpected responses, and HTTP failures.

``AuthError``
    Raised when cookies are missing/invalid, the request is redirected to
    sign-in, or CSRF-token retrieval fails.

``KeyError``
    Raised by child lookup when the requested name is not in the configured
    mapping.

``ValueError``
    Raised when a pause or bonus duration is not positive.

Running the module directly
---------------------------

The module's ``__main__`` example expects a local ``config`` module containing
these attributes::

    cookie_string
    child_name

The example reads the selected child's maximum
screen-time limit and then makes bonus-time requests. Adapt it to your own
configuration, and do not commit real authentication credentials to the
repository.

If ``config.py`` defines a ``save_cookies(cookies)`` callback, the direct
example passes it cookie updates received from Amazon. Without that callback,
updates are retained only for the current process; cookies such as
``session-token`` may rotate after a successful request.

Automation and server deployment
--------------------------------

For a scheduled job, keep your rule logic separate from the client. For
example::

    from parent_dashboard import ParentDashboard

    dashboard = ParentDashboard(
        time_zone="America/New_York",
    )

    child_name = "Bobby D. Tables"
    max_minutes = dashboard.get_max_screentime(child_name)

    # Insert your own decision logic here.
    # Only call add_bonus_time after verifying the endpoint's semantics.

Run the script using a scheduler such as ``systemd`` or cron. In production:

* Store credentials in environment variables or a secrets manager.
* Run the job as a dedicated, unprivileged Linux user.
* Log decisions and outcomes, but never log cookies, CSRF tokens, or full
  authentication headers.
* Handle ``AuthError`` and notify the administrator when manual sign-in is
  required.
* Add persistent state or an idempotency record so a retried job does not
  accidentally award the same bonus more than once.
* Test with a small, controlled bonus and verify the result in the Parent
  Dashboard before enabling automatic awards.
* Do not assume that a browser session will remain valid indefinitely. Amazon
  may require manual MFA or CAPTCHA during browser-based reauthentication.

Example error handling::

    from parent_dashboard import AuthError, ParentDashboardError

    try:
        dashboard.add_bonus_time("Kevin Malone", 10)
    except AuthError as exc:
        # Notify yourself that the session needs attention.
        print(f"Authentication needs attention: {exc}")
    except ParentDashboardError as exc:
        print(f"Parent Dashboard request failed: {exc}")

Troubleshooting
---------------

**``AuthError: No cookies or Amazon username/password``**

Provide valid cookies or both ``username`` and ``password``. Browser login
requires ``pip install "amazon-parent-dashboard[browser]"`` followed by
``playwright install chromium``.

**Redirected to sign-in / invalid cookies**

The session may have expired or been revoked. If credentials are configured,
the client attempts browser-based reauthentication; otherwise obtain a fresh
authenticated session and update the configured cookies.

**HTTP 401 or 403**

The session may be invalid or the endpoint may
require a different request format. For eligible read-only requests, the
client attempts one CSRF refresh and retry. It does not automatically retry
state-changing requests.

**Unexpected time-limit response**

Inspect the raw result of ``get_time_limits(child_name)``. The parser in
``get_max_screentime`` expects ``periodConfigurations`` with a matching
``DayOfWeek`` entry and an integer ``ALL`` value.

Limitations and disclaimer
--------------------------

This is an unofficial client built from browser network captures. It is not
an Amazon-supported SDK, and the endpoints are not guaranteed to remain
available or compatible. The client does not currently discover child IDs,
guarantee session renewal, or verify whether setting bonus time is additive.
Use it only with an account and devices you are authorized to manage, and
verify changes in the Parent Dashboard.
