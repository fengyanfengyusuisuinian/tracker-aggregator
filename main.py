#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tracker 订阅聚合 + 可用性探测。

改进点：
- http/https：发送真实的 BitTorrent announce 请求并解析 bencode 响应，
  不再用 HEAD 状态码判断。
- udp：发送 BEP 15 connect 请求并校验响应。
- ws/wss：完成 WebSocket Upgrade 握手校验。
- 规范化并去重 tracker URL，丢弃缺主机/缺端口的非法条目（如旧的 `udp://`）。
- 无法主动探测的协议单独放入 trackers_unverified.txt，不计入“可用”。

输出文件：
  TrackerServer/tracker.txt              验证可用（向下兼容）
  TrackerServer/trackers_alive.txt       验证可用
  TrackerServer/trackers_merged.txt      拉取、规范化、去重后的完整列表
  TrackerServer/trackers_unverified.txt  无法主动验证的协议条目
  TrackerServer/trackers_failed.txt      探测失败/非法条目及原因
  TrackerServer/sources_failed.txt       拉取失败的数据源
  TrackerServer/bad_tracker.txt          兼容旧名，内容同 sources_failed.txt
"""

import base64
import hashlib
import os
import re
import socket
import ssl
import struct
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote_from_bytes, urlsplit, urlunsplit

# ---------------- 配置 ----------------
SOURCES = 'sources.list'
OUTPUT_DIR = 'TrackerServer'
OUTPUT = os.path.join(OUTPUT_DIR, 'tracker.txt')
BAD_OUTPUT = os.path.join(OUTPUT_DIR, 'bad_tracker.txt')

SOURCE_TIMEOUT = 15           # 数据源请求超时（秒）
HTTP_TIMEOUT = 8              # tracker announce 请求超时（秒）
UDP_TIMEOUT = 4.0             # UDP tracker 等待响应超时（秒）
MAX_RETRIES = 2               # 数据源重试次数
MAX_TRANSIENT_ATTEMPTS = 2    # tracker 超时/5xx 等瞬时失败重试次数
MAX_WORKERS = 40              # 并发线程
CHECK_URL_ALIVE = True        # 启用可用性探测

MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_ANNOUNCE_BYTES = 64 * 1024

SOURCE_UA = 'tracker-sub/2.0'
ANNOUNCE_UA = 'tracker-sub/2.0'

SCHEME_ORDER = [
    'http', 'https', 'udp', 'wss', 'ws',
    'ltseed', 'bcudp', 'bchttp', 'bchttps',
    'dht', 'ptp', 'ftp', 'btsp', 'btih',
]
SCHEME_SET = set(SCHEME_ORDER)
PROBEABLE_SCHEMES = {'http', 'https', 'udp', 'ws', 'wss'}
TRANSIENT_PREFIXES = (
    'timeout', 'network error',
    'HTTP 429', 'HTTP 500', 'HTTP 502', 'HTTP 503', 'HTTP 504',
)

URL_PATTERN = re.compile(
    r'(?i)(?:https?|udp|wss?|ltseed|bcudp|bchttp|bchttps|dht|ptp|ftp|btsp|btih)://[^\s<>"\']+'
)

SSL_CONTEXT = ssl._create_unverified_context()


# ---------------- 工具：解析/规范化 ----------------
def split_line_urls(line: str) -> List[str]:
    """从一行文本中提取 tracker URL（忽略 # 注释及行首编号等噪声）。"""
    line = line.split('#', 1)[0].strip()
    if not line:
        return []
    urls = []
    for match in URL_PATTERN.finditer(line):
        url = match.group(0).rstrip('.,;)]}')
        if url:
            urls.append(url)
    return urls


def normalize_tracker(raw: str) -> Tuple[Optional[str], str]:
    """规范化 tracker URL，返回 (规范化后的 URL 或 None, 错误原因)。"""
    raw = raw.strip()
    if not raw:
        return None, 'empty'
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None, 'malformed URL'
    scheme = parts.scheme.lower()
    if scheme not in SCHEME_SET:
        return None, 'unsupported scheme'
    try:
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None, 'invalid host or port'
    if not host:
        return None, 'missing host'
    if scheme == 'udp' and port is None:
        return None, 'missing UDP port'

    host = host.lower()
    netloc_host = f'[{host}]' if ':' in host else host
    default_port = {'http': 80, 'https': 443, 'ws': 80, 'wss': 443}.get(scheme)
    if port is not None and port != default_port:
        netloc = f'{netloc_host}:{port}'
    else:
        netloc = netloc_host
    path = parts.path
    if scheme in ('http', 'https', 'ws', 'wss') and not path:
        path = '/'
    if scheme == 'udp' and not path:
        path = ''
    return urlunsplit((scheme, netloc, path, parts.query, '')), ''


def sort_urls(urls) -> List[str]:
    grouped: Dict[str, List[str]] = {s: [] for s in SCHEME_ORDER}
    for url in urls:
        scheme = urlsplit(url).scheme.lower()
        grouped.setdefault(scheme, []).append(url)
    ordered: List[str] = []
    for scheme in SCHEME_ORDER:
        ordered.extend(sorted(grouped.get(scheme, [])))
    return ordered


def scheme_counts(urls) -> str:
    counts: Dict[str, int] = {}
    for url in urls:
        scheme = urlsplit(url).scheme.lower()
        counts[scheme] = counts.get(scheme, 0) + 1
    return ', '.join(f'{s}={counts[s]}' for s in SCHEME_ORDER if s in counts) or '-'


# ---------------- 工具：数据源抓取 ----------------
def fetch_source_text(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={'User-Agent': SOURCE_UA, 'Accept': 'text/plain, */*'},
    )
    with urllib.request.urlopen(req, timeout=SOURCE_TIMEOUT, context=SSL_CONTEXT) as resp:
        status = getattr(resp, 'status', resp.getcode())
        if status != 200:
            raise RuntimeError(f'HTTP {status}')
        data = resp.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise RuntimeError('response exceeds size limit')
    return data.decode('utf-8', errors='replace')


def fetch_one_source(url: str) -> Tuple[str, List[str], str]:
    for attempt in range(MAX_RETRIES):
        try:
            text = fetch_source_text(url)
            urls: List[str] = []
            for raw in text.splitlines():
                urls.extend(split_line_urls(raw))
            return url, urls, ''
        except Exception as exc:  # noqa: BLE001
            if attempt == MAX_RETRIES - 1:
                return url, [], f'{url} | {type(exc).__name__}: {exc}'
            time.sleep(1)
    return url, [], f'{url} | unknown error'


# ---------------- bencode ----------------
def bdecode(data: bytes):
    value, _ = _bdecode(data, 0, 0)
    return value


def _bdecode(data: bytes, idx: int, depth: int):
    if depth > 10:
        raise ValueError('nesting too deep')
    if idx >= len(data):
        raise ValueError('unexpected end of data')
    c = data[idx]
    if c == ord('i'):
        end = data.find(b'e', idx + 1)
        if end == -1:
            raise ValueError('unterminated integer')
        raw = data[idx + 1:end]
        if not re.fullmatch(rb'-?(0|[1-9][0-9]*)', raw):
            raise ValueError('invalid integer')
        return int(raw), end + 1
    if c == ord('l'):
        idx += 1
        items = []
        while True:
            if idx >= len(data):
                raise ValueError('unterminated list')
            if data[idx] == ord('e'):
                return items, idx + 1
            item, idx = _bdecode(data, idx, depth + 1)
            items.append(item)
    if c == ord('d'):
        idx += 1
        result = {}
        while True:
            if idx >= len(data):
                raise ValueError('unterminated dict')
            if data[idx] == ord('e'):
                return result, idx + 1
            key, idx = _bdecode(data, idx, depth + 1)
            if not isinstance(key, bytes):
                raise ValueError('dict key must be bytes')
            value, idx = _bdecode(data, idx, depth + 1)
            result[key] = value
    if 48 <= c <= 57:
        colon = data.find(b':', idx)
        if colon == -1:
            raise ValueError('invalid string length')
        length_raw = data[idx:colon]
        if not length_raw.isdigit() or (len(length_raw) > 1 and length_raw.startswith(b'0')):
            raise ValueError('invalid string length')
        length = int(length_raw)
        start = colon + 1
        end = start + length
        if end > len(data):
            raise ValueError('truncated string')
        return data[start:end], end
    raise ValueError('invalid bencode token')


# ---------------- 可用性探测 ----------------
def build_announce_url(url: str) -> str:
    parts = urlsplit(url)
    info_hash = quote_from_bytes(os.urandom(20), safe='')
    peer_id = quote_from_bytes(b'-TS2000-' + os.urandom(12), safe='')
    params = [
        ('info_hash', info_hash),
        ('peer_id', peer_id),
        ('port', '6881'),
        ('uploaded', '0'),
        ('downloaded', '0'),
        ('left', '0'),
        ('compact', '1'),
        ('numwant', '1'),
        ('event', 'started'),
    ]
    query = '&'.join(f'{key}={value}' for key, value in params)
    new_query = f'{parts.query}&{query}' if parts.query else query
    return urlunsplit((parts.scheme, parts.netloc, parts.path or '/', new_query, ''))


def check_http_announce(url: str) -> Tuple[bool, str]:
    announce_url = build_announce_url(url)
    req = urllib.request.Request(
        announce_url,
        headers={'User-Agent': ANNOUNCE_UA, 'Accept': '*/*'},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT, context=SSL_CONTEXT) as resp:
            status = getattr(resp, 'status', resp.getcode())
            if status != 200:
                return False, f'HTTP {status}'
            data = resp.read(MAX_ANNOUNCE_BYTES)
    except urllib.error.HTTPError as exc:
        return False, f'HTTP {exc.code}'
    except (socket.timeout, TimeoutError):
        return False, 'timeout'
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return False, 'timeout'
        return False, f'network error: {reason}'
    except Exception as exc:  # noqa: BLE001
        return False, f'request error: {type(exc).__name__}: {exc}'

    try:
        decoded = bdecode(data)
    except Exception as exc:  # noqa: BLE001
        return False, f'invalid bencode: {exc}'
    if not isinstance(decoded, dict):
        return False, 'response is not a bencoded dict'
    failure = decoded.get(b'failure reason')
    if failure is not None:
        text = failure.decode('utf-8', 'replace') if isinstance(failure, bytes) else str(failure)
        return False, 'failure reason: ' + text[:120]
    if b'interval' in decoded or (b'complete' in decoded and b'incomplete' in decoded):
        return True, 'announce ok'
    return False, 'missing interval/complete/incomplete in response'


def check_udp(url: str) -> Tuple[bool, str]:
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port
    if not host or not port:
        return False, 'missing host or port'
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
    except OSError as exc:
        return False, f'DNS error: {exc}'
    last_error = 'timeout'
    for family, socktype, proto, _, sockaddr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(UDP_TIMEOUT)
            transaction_id = int.from_bytes(os.urandom(4), 'big')
            request = struct.pack('!QII', 0x41727101980, 0, transaction_id)
            sock.sendto(request, sockaddr)
            deadline = time.monotonic() + UDP_TIMEOUT
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    last_error = 'timeout'
                    break
                sock.settimeout(remaining)
                try:
                    data, _ = sock.recvfrom(2048)
                except (socket.timeout, TimeoutError):
                    last_error = 'timeout'
                    break
                if len(data) < 8:
                    continue
                action, reply_tid = struct.unpack('!II', data[:8])
                if reply_tid != transaction_id:
                    continue
                if action == 0 and len(data) >= 16:
                    return True, 'udp connect ok'
                if action == 3:
                    message = data[8:].decode('utf-8', 'replace')[:120]
                    return False, 'udp tracker error: ' + message
                return False, f'unexpected udp action {action}'
        except OSError as exc:
            last_error = f'network error: {exc}'
        finally:
            sock.close()
    return False, last_error


def check_websocket(url: str) -> Tuple[bool, str]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname
    port = parts.port or (443 if scheme == 'wss' else 80)
    if not host:
        return False, 'missing host'
    path = parts.path or '/'
    if parts.query:
        path += '?' + parts.query
    raw = None
    conn = None
    try:
        raw = socket.create_connection((host, port), timeout=HTTP_TIMEOUT)
        conn = raw
        if scheme == 'wss':
            conn = SSL_CONTEXT.wrap_socket(raw, server_hostname=host)
        conn.settimeout(HTTP_TIMEOUT)
        key = base64.b64encode(os.urandom(16)).decode('ascii')
        host_text = f'[{host}]' if ':' in host else host
        default_port = 443 if scheme == 'wss' else 80
        host_header = host_text if port == default_port else f'{host_text}:{port}'
        request = (
            f'GET {path} HTTP/1.1\r\n'
            f'Host: {host_header}\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {key}\r\n'
            'Sec-WebSocket-Version: 13\r\n'
            f'User-Agent: {ANNOUNCE_UA}\r\n'
            '\r\n'
        )
        conn.sendall(request.encode('ascii'))
        response = b''
        while b'\r\n\r\n' not in response and len(response) < 32768:
            chunk = conn.recv(4096)
            if not chunk:
                break
            response += chunk
        head, _, _ = response.partition(b'\r\n\r\n')
        lines = head.decode('latin-1', 'replace').split('\r\n')
        first = lines[0] if lines else 'no response'
        if ' 101 ' not in first:
            return False, f'handshake rejected: {first[:100]}'
        headers = {}
        for line in lines[1:]:
            if ':' in line:
                k, v = line.split(':', 1)
                headers[k.strip().lower()] = v.strip()
        expected = base64.b64encode(
            hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode('ascii')).digest()
        ).decode('ascii')
        if headers.get('sec-websocket-accept', '') != expected:
            return False, 'bad Sec-WebSocket-Accept'
        try:
            conn.sendall(b'\x88\x80' + os.urandom(4))
        except OSError:
            pass
        return True, 'websocket handshake ok'
    except (socket.timeout, TimeoutError):
        return False, 'timeout'
    except OSError as exc:
        return False, f'network error: {exc}'
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        if raw is not None and raw is not conn:
            try:
                raw.close()
            except OSError:
                pass


def test_tracker(url: str) -> Tuple[str, str]:
    scheme = urlsplit(url).scheme.lower()
    if scheme not in PROBEABLE_SCHEMES:
        return 'unverified', f'{scheme} cannot be actively probed'
    detail = ''
    for attempt in range(MAX_TRANSIENT_ATTEMPTS):
        if scheme in ('http', 'https'):
            ok, detail = check_http_announce(url)
        elif scheme == 'udp':
            ok, detail = check_udp(url)
        else:
            ok, detail = check_websocket(url)
        if ok:
            return 'alive', detail
        if attempt + 1 < MAX_TRANSIENT_ATTEMPTS and detail.startswith(TRANSIENT_PREFIXES):
            time.sleep(0.5)
            continue
        break
    return 'failed', detail


# ---------------- 主函数 ----------------
def _write_lines(path: str, lines) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        if lines:
            fh.write('\n'.join(lines) + '\n')


def main() -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    # 1. 读取数据源
    with open(SOURCES, encoding='utf-8') as fh:
        source_items: List[str] = []
        for raw in fh:
            source_items.extend(split_line_urls(raw))
    print(f'[INFO] 读取 {SOURCES} 完成，共 {len(source_items)} 条数据源')

    # 2. 并发抓取上游
    upstreams = [u for u in source_items if urlsplit(u).scheme.lower() in ('http', 'https')]
    direct = [u for u in source_items if urlsplit(u).scheme.lower() not in ('http', 'https')]
    all_urls: List[str] = []
    bad_sources: List[str] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_map = {executor.submit(fetch_one_source, u): u for u in upstreams}
        for future in as_completed(future_map):
            _src, urls, err = future.result()
            if err:
                bad_sources.append(err)
            else:
                all_urls.extend(urls)
    all_urls.extend(direct)
    print(f'[INFO] 抓取完成，合并后 {len(all_urls)} 条 URL')

    # 3. 规范化 + 去重
    unique: Dict[str, None] = {}
    invalid_lines: List[str] = []
    invalid_count = 0
    for raw in all_urls:
        url, why = normalize_tracker(raw)
        if url is None:
            invalid_count += 1
            invalid_lines.append(f'{raw} | invalid URL: {why}')
            continue
        unique.setdefault(url, None)
    supported = sort_urls(unique.keys())
    print(f'[INFO] 规范化去重后 {len(supported)} 条有效 tracker URL，丢弃非法条目 {invalid_count} 条')

    # 4. 可用性探测
    alive: List[str] = []
    unverified: List[str] = []
    failed_lines: List[str] = []
    if CHECK_URL_ALIVE:
        print(f'[INFO] 开始探测 {len(supported)} 条 tracker（HTTP announce / UDP connect / WebSocket 握手）...')
        results: Dict[str, Tuple[str, str]] = {}
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_map = {executor.submit(test_tracker, u): u for u in supported}
            done = 0
            for future in as_completed(future_map):
                url = future_map[future]
                results[url] = future.result()
                done += 1
                if done % 200 == 0 or done == len(supported):
                    print(f'[INFO] 探测进度 {done}/{len(supported)}')
        for url in supported:
            status, detail = results.get(url, ('failed', 'no result'))
            if status == 'alive':
                alive.append(url)
            elif status == 'unverified':
                unverified.append(url)
            else:
                failed_lines.append(f'{url} | {detail}')
        print(
            f'[INFO] 探测完成：可用 {len(alive)}，失败 {len(failed_lines)}，'
            f'无法主动验证 {len(unverified)}，非法 {invalid_count}'
        )
    else:
        alive = list(supported)
        print('[INFO] CHECK_URL_ALIVE=False，跳过探测')

    ordered_alive = sort_urls(alive)

    # 5. 输出文件
    merged_file = os.path.join(OUTPUT_DIR, 'trackers_merged.txt')
    alive_file = os.path.join(OUTPUT_DIR, 'trackers_alive.txt')
    unverified_file = os.path.join(OUTPUT_DIR, 'trackers_unverified.txt')
    failed_file = os.path.join(OUTPUT_DIR, 'trackers_failed.txt')
    failed_sources_file = os.path.join(OUTPUT_DIR, 'sources_failed.txt')

    _write_lines(merged_file, supported)
    _write_lines(alive_file, ordered_alive)
    _write_lines(unverified_file, sort_urls(unverified) if CHECK_URL_ALIVE else [])
    _write_lines(failed_file, failed_lines + invalid_lines if CHECK_URL_ALIVE else [])
    _write_lines(OUTPUT, ordered_alive)
    _write_lines(failed_sources_file, bad_sources)
    _write_lines(BAD_OUTPUT, bad_sources)

    print(f'[OUT] 可用列表 {len(ordered_alive)} 条（{scheme_counts(ordered_alive)}）→ {alive_file}')
    print(f'[OUT] 完整列表 {len(supported)} 条 → {merged_file}')
    print(f'[OUT] 失败数据源 {len(bad_sources)} 条 → {failed_sources_file}')
    print('[DONE] 全部完成')


if __name__ == '__main__':
    main()
