#!/usr/bin/env python3
"""
IA Defensa Feed Ghost Feed Neutralization Service.
Reads config.json, fetches each configured feed, rewrites item links to
web.archive.org, and writes output feed files to feeds/.
"""

import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
import defusedxml.ElementTree as safe_ET
from defusedxml import DefusedXmlException
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import escape
from urllib.parse import urlparse

ARCHIVE_WEB = 'https://web.archive.org/web/'
ARCHIVE_SAVE = 'https://web.archive.org/save/'
ARCHIVE_INTERVAL = 5
ARCHIVE_TIMEOUT = 60
ARCHIVE_ATTEMPTS = 3
ARCHIVE_BACKOFF = 30
ARCHIVE_BACKOFF_MAX = 120

# Bot protection like Cloudflare’s may block a browser user agent that the TLS fingerprint
# gives away, so feeds get fetched as a feed reader first
USER_AGENT_FEED = 'Mozilla/5.0 (compatible; FeedGhost/1.0; +https://github.com/iadefensa/feed-ghost)'
USER_AGENT_BROWSER = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36'

NS_ATOM = 'http://www.w3.org/2005/Atom'
NS_CONTENT = 'http://purl.org/rss/1.0/modules/content/'
NS_DC = 'http://purl.org/dc/elements/1.1/'
NS_MEDIA = 'http://search.yahoo.com/mrss/'
NS_SY = 'http://purl.org/rss/1.0/modules/syndication/'

ET.register_namespace('atom', NS_ATOM)
ET.register_namespace('content', NS_CONTENT)
ET.register_namespace('dc', NS_DC)
ET.register_namespace('media', NS_MEDIA)
ET.register_namespace('sy', NS_SY)

_archive_last_request = float('-inf')


def get_config_edit_url(repo_root):
    try:
        remote = subprocess.check_output(
            ['git', 'remote', 'get-url', 'origin'],
            cwd=repo_root,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        match = re.search(r'github\.com[:/](.+?/[^/]+?)(?:\.git)?$', remote)
        if match:
            return f'https://github.com/{match.group(1)}/edit/main/config.json'
    except Exception:
        pass
    return None


def url_slug(url):
    parsed = urlparse(url)
    raw = (parsed.netloc.rpartition('@')[2] + parsed.path + ('?' + parsed.query if parsed.query else '')).lower()
    return re.sub(r'[^a-z0-9]+', '-', raw).strip('-') or 'feed'


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme not in ('http', 'https'):
            raise urllib.error.URLError(f'Redirect to disallowed scheme: {urlparse(newurl).scheme!r}')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def archive_wait():
    """Space out Internet Archive requests, which get throttled or refused when sent in quick succession"""
    global _archive_last_request
    delay = _archive_last_request + ARCHIVE_INTERVAL - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    _archive_last_request = time.monotonic()


def trigger_save(url):
    """Request a new Internet Archive snapshot of url (fire-and-forget)."""
    archive_wait()
    req = urllib.request.Request(f'{ARCHIVE_SAVE}{url}', headers={'User-Agent': USER_AGENT_BROWSER})
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
        print(f'Triggered Internet Archive re-archive for {url}')
    except Exception as save_err:
        print(f'Could not trigger Internet Archive save for {url}: {save_err}')


def fetch_text(url, timeout, user_agent):
    req = urllib.request.Request(
        url,
        headers={
            'User-Agent': user_agent,
            'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/xml, */*',
        },
    )
    opener = urllib.request.build_opener(_SafeRedirectHandler)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        return raw.decode('latin-1', errors='replace')


def parse_retry_after(value):
    """Seconds requested by a `Retry-After` header (delay or HTTP date), or `None` if missing or invalid"""
    value = (value or '').strip()
    if value.isdigit():
        return int(value)
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return max(0, math.ceil((date - datetime.now(timezone.utc)).total_seconds()))


def fetch_archive(url):
    """Fetch the latest Internet Archive snapshot of url, backing off on throttling and network errors"""
    for attempt in range(1, ARCHIVE_ATTEMPTS + 1):
        archive_wait()
        try:
            return fetch_text(ARCHIVE_WEB + url, ARCHIVE_TIMEOUT, USER_AGENT_BROWSER)
        except urllib.error.HTTPError as err:
            if (err.code != 429 and err.code < 500) or attempt == ARCHIVE_ATTEMPTS:
                raise
            delay = ARCHIVE_BACKOFF * attempt
            retry_after = parse_retry_after(err.headers.get('Retry-After'))
            if retry_after is not None:
                # Retrying sooner than requested is futile, waiting longer would hold up the run
                if retry_after > ARCHIVE_BACKOFF_MAX:
                    raise
                delay = max(delay, retry_after)
            reason = f'HTTP {err.code}'
        except OSError as err:
            if attempt == ARCHIVE_ATTEMPTS:
                raise
            delay = ARCHIVE_BACKOFF * attempt
            reason = getattr(err, 'reason', err)
        print(f'  Internet Archive request failed ({reason}); retrying in {delay} s…')
        time.sleep(delay)


def fetch(url):
    """Fetch url, retrying with a browser user agent and then falling back to the Internet Archive; returns (text, via_archive)"""
    for user_agent in (USER_AGENT_FEED, USER_AGENT_BROWSER):
        try:
            return fetch_text(url, 30, user_agent), False
        except urllib.error.HTTPError as err:
            # After a 403, any failure of the browser retry still leaves the Internet Archive to try
            if err.code not in (403, 429) and user_agent == USER_AGENT_FEED:
                raise
            reason = f'HTTP {err.code}'
            if err.code != 403:
                break
        except OSError as err:
            reason = getattr(err, 'reason', err)
            break
    print(f'  Direct fetch failed ({reason}); trying Internet Archive fallback…')
    try:
        return fetch_archive(url), True
    except OSError as err:
        raise RuntimeError(f'Direct fetch failed ({reason}), and so did the Internet Archive fallback ({err})') from err


def archive(url):
    url = url.strip()
    if not url or url.startswith(ARCHIVE_WEB):
        return url
    return ARCHIVE_WEB + url


def process_rss(root):
    channel = root if root.tag == 'channel' else root.find('channel')
    if channel is None:
        return None, 0

    title_el = channel.find('title')
    feed_title = title_el.text.strip() if title_el is not None and title_el.text else None

    count = 0
    for item in channel.findall('item'):
        count += 1
        link_el = item.find('link')
        if link_el is not None and link_el.text:
            link_el.text = archive(link_el.text.strip())
        # atom:link fallback used by some RSS feeds
        atom_link = item.find(f'{{{NS_ATOM}}}link')
        if atom_link is not None:
            href = atom_link.get('href', '').strip()
            if href:
                atom_link.set('href', archive(href))

    return feed_title, count


def process_atom(root):
    ET.register_namespace('', NS_ATOM)

    title_el = root.find(f'{{{NS_ATOM}}}title')
    feed_title = title_el.text.strip() if title_el is not None and title_el.text else None

    count = 0
    for entry in root.findall(f'{{{NS_ATOM}}}entry'):
        count += 1
        for link in entry.findall(f'{{{NS_ATOM}}}link'):
            rel = link.get('rel', 'alternate')
            if rel in ('alternate', ''):
                href = link.get('href', '').strip()
                if href:
                    link.set('href', archive(href))

    return feed_title, count


def process_feed(xml_text):
    try:
        root = safe_ET.fromstring(xml_text)
    except DefusedXmlException as err:
        raise ValueError(f'Unsafe XML: {err}') from err
    except ET.ParseError as err:
        raise ValueError(f'Invalid XML: {err}') from err

    tag = root.tag
    local_tag = tag.split('}')[-1].lower() if '}' in tag else tag.lower()
    if local_tag == 'html':
        raise ValueError('Received an HTML page instead of a feed (server may have returned an error or redirect page)')
    if tag == f'{{{NS_ATOM}}}feed' or tag == 'feed':
        feed_title, count = process_atom(root)
        return root, feed_title, count
    elif 'rss' in tag or tag == 'channel':
        feed_title, count = process_rss(root)
        return root, feed_title, count
    else:
        # Try RSS as fallback (many feeds use unrecognised root tags)
        feed_title, count = process_rss(root)
        return root, feed_title, count


def write_feed(root, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tree = ET.ElementTree(root)
    ET.indent(tree, space='  ')
    tree.write(path, encoding='unicode', xml_declaration=True)


def generate_index(feeds_info, out_path, now_str, config_edit_url=None):
    if feeds_info:
        items_html = '\n'.join(
            f'\t\t\t\t\t<li class="entry">'
            + (
                f'\t\t\t\t\t\t{escape(info["title"])}'
                ' <span class="note-error">was not reachable yet</span>'
                if info.get('failed')
                else (
                    f'\t\t\t\t\t\t<a href="{escape(info["filename"])}" target="_blank">{escape(info["title"])}</a>'
                    + f' <span>{info["count"]} item{"s" if info["count"] != 1 else ""}</span>'
                    + (
                        ' <span class="note-error">but currently not reachable</span>'
                        if info.get('unreachable')
                        else (' <span class="note-warn">but delayed (falling back to latest Internet Archive snapshot)</span>' if info.get('via_archive') else '')
                    )
                )
            )
            + '\n\t\t\t\t\t</li>'
            for info in feeds_info
        )
        list_html = f'\t\t\t\t<ul class="list-none m-0 p-0">\n{items_html}\n\t\t\t\t</ul>'
    else:
        list_html = '\t\t\t\t<p class="text-sm py-4">No feeds have been generated yet.</p>'

    html = f'''<!DOCTYPE html>
<html lang="en" class="dark">
\t<head>
\t\t<meta charset="utf-8">
\t\t<meta name="viewport" content="width=device-width">
\t\t<title>Neutralized Feeds</title>
\t\t<link rel="stylesheet" href="../setup/default.css">
\t\t<link rel="stylesheet" href="../setup/basecoat.min.css">
\t\t<script src="../setup/tailwind.min.js"></script>
\t\t<style>
\t\t\tspan {{
\t\t\t\tcolor: #9ca3af;
\t\t\t\tfont-size: 75%;
\t\t\t}}

\t\t\tspan:not(span + span) {{
\t\t\t\tmargin-left: .75rem;
\t\t\t}}

\t\t\t.note-error {{
\t\t\t\tcolor: #fca5a5;
\t\t\t}}

\t\t\t.note-warn {{
\t\t\t\tcolor: #fcd34d;
\t\t\t}}
\t\t</style>
\t</head>
\t<body class="bg-zinc-900 pb-2 pt-8 px-2">
\t\t<div class="max-w-3xl mx-auto p-4">
\t\t\t<h1 class="mb-2 text-2xl">Neutralized Feeds</h1>
\t\t\t<p class="mb-8 text-sm">{'<a href="' + escape(config_edit_url) + '">User-configured</a>' if config_edit_url else 'User-configured'} alternative feeds (with item links rewritten to <a href="https://web.archive.org/" target="_blank">the Internet Archive</a>). Last updated: {now_str}.</p>
\t\t\t<section class="border border-[#333] mb-8 px-6 py-2 rounded-md">
{list_html}
\t\t\t</section>
\t\t\t<p class="mt-5">This is a custom fork of <a href="https://github.com/iadefensa/feed-ghost/" target="_blank">a digital defense tool</a> by <a href="https://iadefensa.com/" target="_blank">IA Defensa</a>.</p>
\t\t</div>
\t</body>
</html>'''

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(html)


def main():
    repo_root = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(repo_root, 'config.json')
    feeds_dir = os.path.join(repo_root, 'feeds')

    if not os.path.exists(config_path):
        print('config.json not found; nothing to do. Copy config.example.json to config.json to configure feeds.', file=sys.stderr)
        sys.exit(0)

    with open(config_path, encoding='utf-8') as f:
        config = json.load(f)

    feeds = config.get('feeds', [])
    if not feeds:
        print('No feeds configured in config.json.')
        sys.exit(0)

    now_str = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
    feeds_info = []
    errors = []
    archive_saves = []

    for feed_cfg in feeds:
        url = feed_cfg.get('url', '').strip()
        if not url:
            continue
        name_hint = feed_cfg.get('name', '').strip()
        print(f'Processing: {url}')

        try:
            xml_text, via_archive = fetch(url)
            root, feed_title, count = process_feed(xml_text)
            display_name = name_hint or feed_title or urlparse(url).hostname or 'Feed'
            filename = f'{url_slug(url)}.xml'
            out_path = os.path.join(feeds_dir, filename)
            write_feed(root, out_path)
            feeds_info.append({'title': display_name, 'filename': filename, 'count': count, 'via_archive': via_archive})
            if via_archive:
                archive_saves.append(url)
            print(f'  → feeds/{filename} ({count} item{"s" if count != 1 else ""})')
        except Exception as err:
            print(f'  ERROR: {err}', file=sys.stderr)
            errors.append({'url': url, 'error': str(err)})

    # Saves come last so they cannot eat into the Internet Archive’s rate limit for fetches
    if archive_saves:
        print()
    for url in archive_saves:
        trigger_save(url)

    processed_count = len(feeds_info)

    # Include failed feeds in the index: with a cached file (unreachable) or without (failed).
    failed_urls = {e['url'] for e in errors}
    for feed_cfg in feeds:
        url = feed_cfg.get('url', '').strip()
        if not url or url not in failed_urls:
            continue
        name_hint = feed_cfg.get('name', '').strip()
        filename = f'{url_slug(url)}.xml'
        path = os.path.join(feeds_dir, filename)
        if os.path.exists(path):
            cached_title, cached_count = None, 0
            try:
                with open(path, encoding='utf-8') as f:
                    cached_xml = f.read()
                _, cached_title, cached_count = process_feed(cached_xml)
            except Exception as err:
                print(f'  Warning: failed to read cached feed {path}: {err}', file=sys.stderr)
            feeds_info.append({
                'title': name_hint or cached_title or urlparse(url).hostname or 'Feed',
                'filename': filename,
                'count': cached_count,
                'unreachable': True,
            })
        else:
            feeds_info.append({
                'title': name_hint or urlparse(url).hostname or 'Feed',
                'failed': True,
            })

    feeds_info.sort(key=lambda x: x['title'].lower())

    config_edit_url = get_config_edit_url(repo_root)
    generate_index(feeds_info, os.path.join(feeds_dir, 'index.html'), now_str, config_edit_url)
    print(f'\nDone. {processed_count} feed(s) processed, {len(errors)} error(s).')

    log_lines = [f'Last run: {now_str}', f'Feeds: {processed_count} processed, {len(errors)} error(s)']
    for info in feeds_info:
        if info.get('failed'):
            log_lines.append(f'  · {info["title"]} (could not be generated)')
        elif info.get('unreachable'):
            log_lines.append(f'  · {info["title"]} → {info["filename"]} (not reachable, showing cached file)')
        else:
            via = ' (via Internet Archive)' if info.get('via_archive') else ''
            log_lines.append(f'  · {info["title"]} → {info["filename"]} ({info["count"]} item{"s" if info["count"] != 1 else ""}{via})')
    if errors:
        log_lines.append('Errors:')
        for err in errors:
            parsed = urlparse(err['url'])
            hostname = parsed.hostname or ''
            if ':' in hostname:
                hostname = f'[{hostname}]'
            safe_netloc = hostname
            if parsed.port:
                safe_netloc += f':{parsed.port}'
            safe_url = parsed._replace(netloc=safe_netloc, query='', fragment='').geturl()
            log_lines.append(f'  · {safe_url}: {err["error"]}')
    # Delete feed files not corresponding to any currently configured URL;
    # since filenames are derived from URLs, configured-but-failing feeds are
    # protected automatically—their expected filename is known without fetching
    config_filenames = {
        f'{url_slug(fc.get("url", "").strip())}.xml'
        for fc in feeds if fc.get('url', '').strip()
    }
    deleted = []
    if os.path.isdir(feeds_dir):
        for fname in sorted(os.listdir(feeds_dir)):
            if fname.endswith('.xml') and fname not in config_filenames:
                os.remove(os.path.join(feeds_dir, fname))
                deleted.append(fname)
    if deleted:
        print(f'\nDeleted {len(deleted)} stale feed file(s): {", ".join(deleted)}')
        log_lines.append(f'Deleted: {", ".join(deleted)}')

    with open(os.path.join(repo_root, 'generate-feeds.log'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(log_lines) + '\n')

    if errors:
        print('\nErrors:')
        for err in errors:
            print(f'  {err["url"]}: {err["error"]}')
        if not processed_count:
            sys.exit(1)


if __name__ == '__main__':
    main()