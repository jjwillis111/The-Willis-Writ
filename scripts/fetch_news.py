#!/usr/bin/env python3
"""Build news.json for the Legal Wire newspaper on the site.

Runs four times daily in GitHub Actions (see .github/workflows/news.yml). Standard library only.
Each feed is fetched on its own. If one fails, the stories from its last good run are
kept, so one broken source never empties the paper.

Output: news.json with {"updated": ISO time, "items": [...], "status": {...}}.
Each item: section, title, url, source, date, feed. Headlines and links only.
"""
import json
from html.parser import HTMLParser
from time import sleep
import re
import sys
import html
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime

OUT = sys.argv[1] if len(sys.argv) > 1 else 'news.json'
UA = 'The-Willis-Writ-news/1.0 (+https://github.com/jjwillis111/The-Willis-Writ)'
PER_FEED = 12
PRIVACY = (r'\b(?:privacy|data (?:protection|security|breach(?:es)?|brokers?|minimization)|'
           r'personal (?:information|data)|COPPA|HIPAA|biometric\w*|surveillance|geolocation|'
           r'identity theft|facial recognition|wiretapp?\w*|sensitive data|health data|tracking technologies)\b')
SEC = 'https://www.sec.gov/enforcement-litigation/'


FR = 'https://www.federalregister.gov/api/v1/documents.json'

# Sections: sec, privacy, regs, congress, scotus.
# kind "rss" reads an RSS or Atom feed. kind "fr" queries the Federal Register API.
FEEDS = [
    # SEC: confirmed on sec.gov/about/rss-feeds
    {'id': 'sec-press', 'section': 'sec', 'source': 'SEC Press Releases', 'kind': 'rss',
     'url': 'https://www.sec.gov/news/pressreleases.rss'},
    *[{'id': key, 'section': 'sec', 'source': name, 'kind': 'sec',
       'url': SEC + path, 'limit': 24} for key, name, path in [
        ('sec-lit', 'SEC Litigation Release', 'litigation-releases'),
        ('sec-admin', 'SEC Administrative Proceeding', 'administrative-proceedings'),
        ('sec-susp', 'SEC Trading Suspension', 'trading-suspensions')]],
    {'id': 'sec-speech', 'section': 'sec', 'source': 'SEC Speeches and Statements', 'kind': 'rss',
     'url': 'https://www.sec.gov/news/speeches-statements.rss'},

    {'id': 'sec-analysis', 'section': 'sec', 'source': 'Securities Docket', 'kind': 'rss',
     'url': 'https://www.securitiesdocket.com/feed/', 'limit': 6,
     'require': r'\b(?:SEC|securities and exchange commission)\b'},
    {'id': 'privacy-insider', 'section': 'privacy', 'source': 'Data Privacy + Cybersecurity Insider', 'kind': 'rss',
     'url': 'https://www.dataprivacyandsecurityinsider.com/feed/', 'limit': 8},

    # Regulations: Federal Register API (documented as needing no key)
    {'id': 'fr-sec', 'section': 'regs', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'securities-and-exchange-commission',
                'conditions[type][]': ['RULE', 'PRORULE']}},
    {'id': 'fr-ftc', 'section': 'regs', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'federal-trade-commission',
                'conditions[type][]': ['RULE', 'PRORULE']}},

    # Privacy: FTC consent orders appear in the Federal Register as notices, so the API
    # supplement indexed announcements with notices and comment opportunities.
    {'id': 'ftc-index', 'section': 'privacy', 'kind': 'index', 'source': 'FTC',
     'url': 'https://www.ftc.gov/news-events/news/press-releases',
     'query': 'privacy OR "data security" OR COPPA OR "data brokers"', 'require': PRIVACY},
    {'id': 'hhs-index', 'section': 'privacy', 'kind': 'index', 'source': 'HHS',
     'url': 'https://www.hhs.gov/press-room', 'query': 'HIPAA', 'require': r'\bHIPAA\b'},
    {'id': 'fr-consent', 'section': 'regs', 'source': 'Federal Register (FTC)', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'federal-trade-commission',
                'conditions[term]': '"consent"', 'conditions[type][]': ['NOTICE']}},
    {'id': 'fr-cyber', 'section': 'regs', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[term]': '"cybersecurity"', 'conditions[type][]': ['RULE','PRORULE']}},
    {'id': 'fr-health', 'section': 'privacy', 'source': 'Federal Register (HHS)', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'health-and-human-services-department',
                'conditions[term]': '"HIPAA" "privacy"', 'conditions[type][]': ['RULE','PRORULE']}},
    {'id': 'fr-coppa', 'section': 'privacy', 'source': 'Federal Register (FTC)', 'kind': 'fr',
     'params': {'conditions[agencies][]': 'federal-trade-commission', 'conditions[term]': 'COPPA'}},
    {'id': 'fr-data', 'section': 'privacy', 'source': 'Federal Register', 'kind': 'fr',
     'params': {'conditions[term]': '"data broker"', 'conditions[type][]': ['RULE','PRORULE','NOTICE']}},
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

    # GovInfo timestamps indicate posting dates, not enactment dates.
    {'id': 'gpo-enrolled', 'section': 'congress', 'source': 'GovInfo · Enrolled bill', 'kind': 'rss',
     'url': 'https://www.govinfo.gov/rss/bills-enr.xml'},
    {'id': 'gpo-laws', 'section': 'congress', 'source': 'GovInfo · Public law', 'kind': 'rss',
     'url': 'https://www.govinfo.gov/rss/plaw.xml'},
    {'id': 'gpo-bills', 'section': 'congress', 'source': 'GovInfo · Bill or resolution', 'kind': 'rss',
     'url': 'https://www.govinfo.gov/rss/bills.xml', 'limit': 25,
     'require': PRIVACY + '|' + r'\b(privacy|data protection|securities|exchange commission|investigat\w*|cyber\w*|consumer|artificial intelligence|biometric|financial)\b'},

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
        if feed.get('require') and not re.search(feed['require'], title + ' ' + clean(fields.get('description') or fields.get('summary')), re.I):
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
    params += [('per_page', '50' if feed['section'] == 'privacy' or feed['id'] == 'fr-cyber' else str(PER_FEED)), ('order', 'newest'),
               ('fields[]', 'title'), ('fields[]', 'html_url'), ('fields[]', 'publication_date'), ('fields[]', 'type'), ('fields[]', 'abstract')]
    data = json.loads(get(FR + '?' + urllib.parse.urlencode(params)))
    items = []
    for d in data['results']:
        title, url = clean(d.get('title')), d.get('html_url') or ''
        summary = title + ' ' + clean(d.get('abstract'))
        related = bool(re.search(PRIVACY, summary, re.I))
        if feed['id'] == 'fr-cyber' and not re.search(r'cyber|information security|incident reporting', summary, re.I):
            continue
        if feed['section'] == 'privacy' and not related:
            continue
        if feed['id'] == 'fr-health' and not re.search(r'privacy|security rule|breach', title, re.I):
            continue
        if feed['id'] == 'fr-consent' and not re.search(r'consent|analysis to aid', title, re.I):
            continue
        if title and url.startswith('http'):
            items.append({'section': feed['section'], 'title': title, 'url': url,
                          'source': feed['source'] + ' · ' + d['type'], 'date': d['publication_date'],
                          'feed': feed['id'], 'privacy': related})
    return items


class ReleaseTable(HTMLParser):
    """Read the dated SEC table, selecting the case rather than related exhibits."""
    def __init__(self, feed):
        super().__init__()
        self.config, self.items = feed, []
        self.row = self.link = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row, self.links = [], []
        elif self.row is not None and tag == 'a':
            self.link = (dict(attrs).get('href', ''), [])

    def handle_data(self, text):
        if self.row is not None:
            self.row.append(text)
            if self.link:
                self.link[1].append(text)

    def handle_endtag(self, tag):
        if tag == 'a' and self.link:
            self.links.append(self.link)
            self.link = None
        if tag != 'tr' or self.row is None:
            return
        line = clean(' '.join(self.row))
        self.row = None
        match = re.search(r'\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),\s+(\d{4})', line)
        if not match:
            return
        date = datetime.strptime(' '.join(match.groups()), '%b %d %Y').date().isoformat()
        number = re.search(r'\b(?:LR|34|33|IA|IC|AAER)-\d+', line, re.I)
        for href, parts in self.links:
            url = urllib.parse.urljoin(self.config['url'], href)
            title = clean(' '.join(parts))
            if not title or urllib.parse.urlsplit(url).hostname not in ('www.sec.gov', 'sec.gov'):
                continue
            if not re.search(r'/(?:enforcement-litigation/[^/]+/|files/litigation/|litigation/)', url):
                continue
            if self.config['id'] == 'sec-newsroom':
                kind = re.match(r'(Litigation Release|Administrative Proceeding|Trading Suspension)s?\b', title, re.I)
                if not kind:
                    continue
                feed_id = {'litigation release': 'sec-lit', 'administrative proceeding': 'sec-admin',
                           'trading suspension': 'sec-susp'}[kind[1].lower()]
                config = next(f for f in FEEDS if f['id'] == feed_id)
                title = title[kind.end():].lstrip(' :-')
            else:
                config = self.config
            if number and number[0] not in title:
                title += ' (' + number[0] + ')'
            self.items.append(dict(section='sec', title=title, url=url, date=date,
                                   source=config['source'], feed=config['id']))
            break


def fetch_sec(feed):
    # Prefer the machine-readable feed. Log both routes independently so a
    # blocked request can be distinguished from a change in table markup.
    for route in ('rss', 'table'):
        sleep(1)
        try:
            if route == 'rss':
                data = get(feed['url'] + '/rss')
                try:
                    rows = parse_rss(data, feed)
                except ET.ParseError:
                    # Some SEC titles contain literal ampersands in company names.
                    fixed = re.sub(rb'&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)', b'&amp;', data)
                    rows = parse_rss(fixed, feed)
            else:
                table = ReleaseTable(feed)
                table.feed(get(feed['url']).decode('utf-8'))
                rows = table.items
            rows = [row for row in rows if row['date'] and
                    urllib.parse.urlsplit(row['url']).hostname in ('sec.gov', 'www.sec.gov')]
            if not rows:
                raise ValueError('No dated SEC releases')
            print(feed['id'], 'using SEC', route)
            return rows
        except (OSError, ValueError, ET.ParseError) as exc:
            print(feed['id'], route, str(exc)[:120])
            if route == 'table':
                raise


def newsroom():
    # A rolling cross-section, not a complete history of any docket.
    url = 'https://www.sec.gov/newsroom/whats-new'
    table = ReleaseTable({'url': url, 'id': 'sec-newsroom'})
    sleep(1)
    table.feed(get(url).decode('utf-8'))
    return table.items


def identity(item):
    return re.sub(r'[^a-z0-9]', '', re.sub(r' \((?:LR|34|IA|33)-\d+\)$', '', item['title']).lower())


def indexed_releases(feed, today):
    """Accept only results credited to the requested government publisher."""
    domain = urllib.parse.urlsplit(feed['url']).hostname.removeprefix('www.')
    path = feed['url'].split('www.', 1)[1] + '/'
    if feed.get('query'):
        path += ' (' + feed['query'] + ')'
    query = urllib.parse.urlencode({'q': 'site:' + path, 'hl': 'en-US', 'gl': 'US', 'ceid': 'US:en'})
    root = ET.fromstring(get('https://news.google.com/rss/search?' + query))
    items = []
    for node in root.findall('./channel/item'):
        publisher = node.find('source')
        if publisher is None or urllib.parse.urlsplit(publisher.get('url', '')).hostname not in (domain, 'www.' + domain):
            continue
        url = (node.findtext('link') or '').strip()
        if not url.startswith('https://news.google.com/rss/articles/'):
            continue
        date = to_iso(node.findtext('pubDate'))
        title = clean(node.findtext('title')).removesuffix(' - ' + clean(publisher.text))
        if feed.get('require') and not re.search(feed['require'], title, re.I):
            continue
        if not title or not cutoff() <= date[:10] <= today:
            continue
        if title.lower() in ('litigation releases', 'administrative proceedings', 'trading suspensions'):
            continue
        items.append(dict(section=feed['section'], title=title, url=url, date=date,
                          source=feed['source'] + ' via Google News', feed=feed['id'], indexed=True))
    return items


def load_old():
    try:
        with open(OUT, encoding='utf-8') as f:
            return json.load(f).get('items', [])
    except (OSError, ValueError):
        return []


def cutoff():
    return (datetime.now(timezone.utc).date() - timedelta(days=120)).isoformat()


def main():
    # Only reuse results stamped by a successful automated retrieval.
    old = [i for i in load_old() if i.get('retrieved')]
    today = datetime.now(timezone.utc).date().isoformat()
    items, status = [], {}
    for feed in FEEDS:
        try:
            if feed['kind'] == 'sec':
                got = fetch_sec(feed)
            elif feed['kind'] == 'index':
                got = indexed_releases(feed, today)
            elif feed['kind'] == 'fr':
                got = fetch_fr(feed)
            else:
                got = parse_rss(get(feed['url']), feed)
            got = [i for i in got if i['date'] and i['date'][:10] <= today
                   and urllib.parse.urlsplit(i['url']).scheme in ('http', 'https')
                   and urllib.parse.urlsplit(i['url']).hostname]
            if not got and not (feed.get('require') or feed['id'] in ('fr-cyber', 'fr-consent') or
                                (feed['section'] == 'privacy' and feed['kind'] == 'fr')):
                raise ValueError('No usable dated stories')
            for item in got:
                item['retrieved'] = today
            # Short feeds roll over between runs. Preserve recent matches, but
            # never report them as new results or overwrite an updated story.
            if feed.get('require'):
                current = {i['url'] for i in got}
                items.extend(i for i in old if i.get('feed') == feed['id'] and i['url'] not in current
                             and (datetime.fromisoformat(today) - datetime.fromisoformat(i['date'][:10])).days <= 30)
            items.extend(got)
            status[feed['id']] = 'ok (%d)' % len(got)
        except Exception as exc:
            kept = [i for i in old if i.get('feed') == feed['id']]
            for item in kept:
                item.pop('newsroom', None)
                item['cached'] = True
            items += kept
            print('::warning::Could not refresh ' + feed['id'])
            reason = 'HTTP %d' % exc.code if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
            status[feed['id']] = 'error: %s (kept %d)' % (reason, len(kept))
        print(feed['id'], status[feed['id']])

    missing = {key for key in ('sec-lit','sec-admin','sec-susp') if status[key].startswith('error')}
    if missing:
        try:
            updates = [i for i in newsroom() if i['feed'] in missing and cutoff() <= i['date'] <= today]
            print('SEC newsroom additions or confirmations:', len(updates))
            for entry in updates:
                entry['newsroom'] = True
                entry['retrieved'] = today
            previous = {entry['url']: entry for entry in items}
            for entry in updates:
                if entry['url'] in previous:
                    entry['title'] = previous[entry['url']]['title']
            items = updates + items
            for key in missing:
                count = sum(i['feed'] == key for i in updates)
                if count:
                    status[key] += ' (newsroom %d)' % count
        except (ValueError, OSError) as exc:
            print('::warning::SEC newsroom unavailable', str(exc)[:120])
    for key in sorted(missing):
        feed = next(f for f in FEEDS if f['id'] == key)
        try:
            indexed = indexed_releases(feed, today)
            if not indexed:
                print('No matching indexed releases for', key)
                continue
            # Index results describe publication discovery, not an official
            # docket date. Merge with recent cached copies on subsequent runs.
            existing = {identity(i) for i in items if i['feed'] == key and not i.get('indexed')}
            indexed = [i for i in indexed if identity(i) not in existing]
            for item in indexed:
                item['retrieved'] = today
            items = indexed + items
            status[key] += ' (indexed %d)' % len(indexed)
            print(key, status[key])
        except (OSError, ValueError, ET.ParseError) as exc:
            print('::warning::SEC index unavailable', key, str(exc)[:100])
    limits = {f['id']: f.get('limit', PER_FEED) for f in FEEDS}
    # The same Federal Register notice can appear in several queries.
    # Preserve its privacy tag even when the regulations copy wins.
    privacy_urls = {it['url'] for it in items if it.get('privacy') or it['section'] == 'privacy'}
    seen, unique, cases = set(), [], set()
    oldest = cutoff()
    for it in sorted(items, key=lambda x: x['date'], reverse=True):
        if it['date'][:10] < oldest or not limits[it['feed']] or it['url'] in seen:
            continue
        if it['feed'] in missing or it.get('indexed'):
            case = (it['feed'], identity(it), it['date'][:10])
            if case in cases:
                continue
            cases.add(case)
        limits[it['feed']] -= 1
        seen.add(it['url'])
        if it['url'] in privacy_urls or re.search(PRIVACY, it['title'], re.I):
            it['privacy'] = True
        unique.append(it)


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
