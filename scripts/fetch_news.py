#!/usr/bin/env python3
"""Build news.json for the Legal Wire newspaper on the site.

Runs four times daily in GitHub Actions (see .github/workflows/news.yml). Standard library only.
Each feed is fetched on its own. If one fails, the stories from its last good run are
kept, so one broken source never empties the paper.

Output: news.json with {"updated": ISO time, "items": [...], "status": {...}}.
Each item: section, title, url, source, date, feed. Headlines and links only.
"""
import json
import re
import sys
import html
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

OUT = sys.argv[1] if len(sys.argv) > 1 else 'news.json'
UA = 'The-Willis-Writ-news/1.0 (+https://github.com/jjwillis111/The-Willis-Writ)'
PER_FEED = 12
MAX_ITEMS = 220

FR = 'https://www.federalregister.gov/api/v1/documents.json'

# Sections: sec, privacy, regs, congress, scotus.
# kind "rss" reads an RSS or Atom feed. kind "fr" queries the Federal Register API.
FEEDS = [
    # SEC: confirmed on sec.gov/about/rss-feeds
    {'id': 'sec-press', 'section': 'sec', 'source': 'SEC Press Releases', 'kind': 'rss',
     'url': 'https://www.sec.gov/news/pressreleases.rss'},
    # Enforcement feeds return 403. The SEC section links to those dockets directly.
    {'id': 'sec-speech', 'section': 'sec', 'source': 'SEC Speeches and Statements', 'kind': 'rss',
     'url': 'https://www.sec.gov/news/speeches-statements.rss'},

    # Regulations: Federal Register API (documented as needing no key)
    {'id': 'fr-sec', 'section': 'regs', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'securities-and-exchange-commission',
                'conditions[type][]': ['RULE', 'PRORULE']}},
    {'id': 'fr-ftc', 'section': 'regs', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'federal-trade-commission',
                'conditions[type][]': ['RULE', 'PRORULE']}},

    # Privacy: FTC consent orders appear in the Federal Register as notices, so the API
    # stands in for the FTC press release feed, which refuses automated requests.
    {'id': 'fr-ftc-notices', 'section': 'privacy', 'source': 'Federal Register (FTC)', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'federal-trade-commission',
                'conditions[term]': 'privacy',
                'conditions[type][]': ['NOTICE']}, 'limit': 8},
    {'id': 'fr-privacy', 'section': 'privacy', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[term]': 'privacy "data security"',
                'conditions[type][]': ['RULE', 'PRORULE']}, 'limit': 8},
    {'id': 'calprivacy', 'section': 'privacy', 'source': 'CalPrivacy', 'kind': 'rss',
     'url': 'https://privacy.ca.gov/category/content-types/news/feed/', 'limit': 8},
    {'id': 'insideprivacy', 'section': 'privacy', 'source': 'Inside Privacy (Covington)', 'kind': 'rss',
     'url': 'https://www.insideprivacy.com/feed/', 'limit': 8},
    {'id': 'dataprotection', 'section': 'privacy', 'source': 'Data Protection Report', 'kind': 'rss',
     'url': 'https://www.dataprotectionreport.com/feed/', 'limit': 8},

    # Congress: Congress.gov feeds
    {'id': 'cg-president', 'section': 'congress', 'source': 'Congress.gov, sent to the President', 'kind': 'rss', 'bill': True,
     'url': 'https://www.congress.gov/rss/presented-to-president.xml'},
    {'id': 'gpo-laws', 'section': 'congress', 'source': 'GovInfo, public laws', 'kind': 'rss',
     'url': 'https://www.govinfo.gov/rss/plaw.xml'},
    {'id': 'gpo-bills', 'section': 'congress', 'source': 'GovInfo, bill texts', 'kind': 'rss',
     'url': 'https://www.govinfo.gov/rss/bills.xml', 'limit': 8,
     'require': r'\b(privacy|data protection|securities|exchange commission|investigat\w*|cyber\w*|consumer|artificial intelligence|biometric|financial)\b'},

    # Supreme Court (supremecourt.gov RSS returned a web page to the bot, so SCOTUSblog only)
    {'id': 'scotusblog', 'section': 'scotus', 'source': 'SCOTUSblog', 'kind': 'rss',
     'url': 'https://www.scotusblog.com/feed/'},
]


def get(url, timeout=25):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(text):
    text = html.unescape(re.sub(r'<[^>]+>', ' ', text or ''))
    text = text.replace('\u2014', ' - ').replace('\u2013', '-')
    return re.sub(r'\s+', ' ', text).strip()


def trim(text, n):
    return text if len(text) <= n else text[:n].rsplit(' ', 1)[0].rstrip(',;:') + '...'


def to_iso(value):
    """Return an ISO UTC string for an RSS or Atom date, or '' if it cannot be read."""
    value = (value or '').strip()
    if not value:
        return ''
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return ''
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def local(tag):
    return tag.rsplit('}', 1)[-1]


def parse_rss(data, feed):
    root = ET.fromstring(data)
    items = []
    if local(root.tag) not in ('rss', 'RDF', 'feed'):
        raise ValueError('Unexpected document')
    for node in root.iter():
        name = local(node.tag)
        if name not in ('item', 'entry'):
            continue
        fields = {}
        link = ''
        for child in node:
            cn = local(child.tag)
            if cn == 'link' and child.get('rel', 'alternate') == 'alternate':
                link = child.get('href') or (child.text or '').strip() or link
            elif cn not in fields:
                fields[cn] = child.text or ''
        title = clean(fields.get('title'))
        link = link or clean(fields.get('guid'))
        date = to_iso(fields.get('pubDate') or fields.get('published') or fields.get('date') or fields.get('updated'))
        source = feed['source']
        if feed.get('bill'):
            m = re.match(r'^([A-Za-z.\s]{1,16}\d+):\s*(.+)$', title)
            if m:
                source = '%s (%s)' % (m.group(1).strip(), feed['source'])
                title = m.group(2).strip()
            elif re.match(r'^[A-Za-z.]+\d+$', title):
                full = trim(clean(fields.get('description')), 150)
                source = '%s (%s)' % (title, feed['source'])
                title = full or title
        if feed.get('require') and not re.search(feed['require'], title, re.I):
            continue
        if title and link.startswith('http'):
            item = {'section': feed['section'], 'title': title, 'url': link,
                    'source': source, 'date': date, 'feed': feed['id']}
            if feed.get('desc'):
                d = clean(fields.get('description') or fields.get('summary') or fields.get('content'))
                if d and d != title:
                    item['desc'] = d if len(d) <= 240 else d[:240].rsplit(' ', 1)[0] + '...'
            items.append(item)
    return items


def fetch_fr(feed):
    params = []
    for key, value in feed['params'].items():
        for v in (value if isinstance(value, list) else [value]):
            params.append((key, v))
    params += [('per_page', str(PER_FEED)), ('order', 'newest'),
               ('fields[]', 'title'), ('fields[]', 'html_url'), ('fields[]', 'publication_date'), ('fields[]', 'type'), ('fields[]', 'abstract')]
    data = json.loads(get(FR + '?' + urllib.parse.urlencode(params)))
    items = []
    for d in data['results']:
        title, url = clean(d.get('title')), d.get('html_url') or ''
        if feed['section'] == 'privacy' and not re.search(
                r'\b(privacy|data (?:security|protection|breach)|personal (?:information|data)|COPPA|HIPAA|biometric\w*)\b',
                title + ' ' + clean(d.get('abstract')), re.I):
            continue
        if title and url.startswith('http'):
            items.append({'section': feed['section'], 'title': title, 'url': url,
                          'source': feed['source'] + ' · ' + d['type'], 'date': d['publication_date'],
                          'feed': feed['id']})
    return items


def load_old():
    try:
        with open(OUT, encoding='utf-8') as f:
            return json.load(f).get('items', [])
    except (OSError, ValueError):
        return []


def main():
    old = load_old()
    items, status = [], {}
    for feed in FEEDS:
        try:
            if feed.get('debug'):
                print('RAW', feed['id'], get(feed['url'])[:1800].decode('utf-8', 'replace'))
            got = fetch_fr(feed) if feed['kind'] == 'fr' else parse_rss(get(feed['url']), feed)
            today = datetime.now(timezone.utc).date().isoformat()
            got = [i for i in got if i['date'] and i['date'][:10] <= today
                   and urllib.parse.urlsplit(i['url']).scheme in ('http', 'https')
                   and urllib.parse.urlsplit(i['url']).hostname]
            if not got and not (feed.get('require') or feed['section'] == 'privacy' and feed['kind'] == 'fr'):
                raise ValueError('No usable dated stories')
            got.sort(key=lambda x: x['date'], reverse=True)
            items += got[:feed.get('limit', PER_FEED)]
            status[feed['id']] = 'ok (%d)' % len(got)
        except Exception as exc:
            kept = [i for i in old if i.get('feed') == feed['id']]
            items += kept
            print('::warning::Could not refresh ' + feed['id'])
            reason = 'HTTP %d' % exc.code if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            status[feed['id']] = 'error: %s (kept %d)' % (reason, len(kept))
        print(feed['id'], status[feed['id']])

    seen, unique = set(), []
    for it in sorted(items, key=lambda x: x['date'], reverse=True):
        if it['url'] in seen:
            continue
        seen.add(it['url'])
        unique.append(it)
    unique = unique[:MAX_ITEMS]

    if not unique or sum(v.startswith('ok') for v in status.values()) * 2 < len(FEEDS):
        sys.exit('Too few healthy sources. Keeping previous edition.')
    out = {'updated': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
           'items': unique, 'status': status}
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
        f.write('\n')
    print('Wrote %d items to %s' % (len(unique), OUT))


if __name__ == '__main__':
    main()
