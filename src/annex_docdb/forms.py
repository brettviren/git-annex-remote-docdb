# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""HTML pages as a login sees them: their forms, title and messages.

A login through single sign-on is a walk through pages, each with a form to
answer (choose an identity provider, give a username and password, pass a
SAML response on).  :func:`parse` finds what a page has; :mod:`.auth`
decides how to answer it.  Only the standard library's HTML parser is used.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin


@dataclass
class Input:
    name: str
    type: str = "text"
    value: str = ""
    #: For a select: the values of its options, the chosen one first if one is.
    options: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Form:
    action: str
    method: str = "GET"
    id: str = ""
    inputs: list[Input] = field(default_factory=list)

    def field(self, name: str) -> Input | None:
        return next((i for i in self.inputs if i.name == name), None)

    def has_type(self, kind: str) -> bool:
        return any(i.type == kind for i in self.inputs)

    def values(self) -> dict[str, str]:
        """What the form sends as it is: its hidden and filled fields, the first option of a select.

        Buttons, checkboxes and radio buttons that are not checked are left out.
        """
        out: dict[str, str] = {}
        for i in self.inputs:
            if not i.name or i.type in ("submit", "button", "image", "reset"):
                continue
            if i.type in ("checkbox", "radio") and i.value is None:
                continue
            if i.type == "select":
                out[i.name] = i.options[0][0] if i.options else ""
            else:
                out.setdefault(i.name, i.value or "")
        return out


@dataclass
class Page:
    url: str
    title: str = ""
    forms: list[Form] = field(default_factory=list)
    #: Text of elements that look like messages to the person (errors, notices).
    messages: list[str] = field(default_factory=list)
    #: Words that say a person must prove they are one (a captcha), if the page has them.
    captcha: str = ""


_MESSAGE_CLASS = re.compile(r"\b(error|alert|warning|ping-messages|message|feedback)\b", re.IGNORECASE)
_CAPTCHA_CLASS = re.compile(r"\b(g-recaptcha|h-captcha|cf-turnstile|frc-captcha)\b", re.IGNORECASE)


class _Parser(HTMLParser):
    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.page = Page(url)
        self._form: Form | None = None
        self._select: Input | None = None
        self._option: tuple[str, bool] | None = None
        self._option_text: list[str] = []
        self._title: list[str] | None = None
        self._message_depth = 0
        self._message: list[str] = []
        self._depth = 0
        self._hidden_id: str | None = None
        self._hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        self._depth += 1
        if tag == "title":
            self._title = []
        elif tag == "form":
            self._form = Form(action=urljoin(self.page.url, html.unescape(a.get("action") or self.page.url)),
                              method=(a.get("method") or "GET").upper(), id=a.get("id", ""))
            self.page.forms.append(self._form)
        elif tag == "input" and self._form is not None:
            kind = (a.get("type") or "text").lower()
            value: str | None = a.get("value", "")
            if kind in ("checkbox", "radio") and "checked" not in a:
                value = None
            self._form.inputs.append(Input(a.get("name", ""), kind, value))
        elif tag == "textarea" and self._form is not None:
            self._form.inputs.append(Input(a.get("name", ""), "textarea", ""))
        elif tag == "select" and self._form is not None:
            self._select = Input(a.get("name", ""), "select")
            self._form.inputs.append(self._select)
        elif tag == "option" and self._select is not None:
            self._option = (a.get("value"), "selected" in a)
            self._option_text = []
        if tag in ("div", "span", "p", "li") and _MESSAGE_CLASS.search(a.get("class", "")):
            if not self._message_depth:
                self._message = []
            self._message_depth += 1
        if _CAPTCHA_CLASS.search(a.get("class", "")) or "data-sitekey" in a:
            self.page.captcha = self.page.captcha or (a.get("class") or "a captcha")
        if tag == "div" and a.get("id") == "captchaEnabled":   # Ping's sign-on pages
            self._hidden_id, self._hidden = "captchaEnabled", []

    def handle_endtag(self, tag):
        self._depth -= 1
        if tag == "title" and self._title is not None:
            self.page.title = " ".join("".join(self._title).split())
            self._title = None
        elif tag == "form":
            self._form = None
        elif tag == "select":
            self._select = None
        elif tag == "option" and self._select is not None and self._option is not None:
            text = " ".join("".join(self._option_text).split())
            value = self._option[0] if self._option[0] is not None else text
            if self._option[1]:
                self._select.options.insert(0, (value, text))
            else:
                self._select.options.append((value, text))
            self._option = None
        elif tag == "div" and self._hidden_id:
            if "".join(self._hidden).strip().lower() == "true":
                self.page.captcha = self.page.captcha or "a captcha (captchaEnabled)"
            self._hidden_id = None
        if tag in ("div", "span", "p", "li") and self._message_depth:
            self._message_depth -= 1
            if not self._message_depth:
                text = " ".join("".join(self._message).split())
                if text and text not in self.page.messages:
                    self.page.messages.append(text)

    def handle_data(self, data):
        if self._title is not None:
            self._title.append(data)
        if self._option is not None:
            self._option_text.append(data)
        if self._message_depth:
            self._message.append(data)
        if self._hidden_id:
            self._hidden.append(data)
        if self._form is not None and self._form.inputs and self._form.inputs[-1].type == "textarea":
            self._form.inputs[-1].value += data


def parse(text: str, url: str) -> Page:
    """The forms, title and messages of the HTML ``text`` that was had from ``url``."""
    p = _Parser(url)
    try:
        p.feed(text)
        p.close()
    except (AssertionError, ValueError):  # broken markup: keep what was understood
        pass
    return p.page


def text_of(fragment: str) -> str:
    """Plain text of an HTML fragment."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())
