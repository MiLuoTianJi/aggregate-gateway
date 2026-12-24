"""Collect official site icons for offline desktop use. Never runs in the app."""
import concurrent.futures
import hashlib
import json
from html.parser import HTMLParser
from pathlib import Path
import subprocess
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'bridge' / 'web' / 'logos'
BRANDS = {
    'qwenwork': 'https://qwenwork.cn/', 'comate': 'https://comate.baidu.com/',
    'aider': 'https://aider.chat/', 'kiro': 'https://kiro.dev/', 'replit': 'https://replit.com/',
    'cline': 'https://cline.bot/', 'roo-code': 'https://roocode.com/',
    'continue': 'https://www.continue.dev/', 'amazon-q': 'https://aws.amazon.com/q/developer/',
    'workbuddy': 'https://www.workbuddy.cn/',
    'trae': 'https://www.trae.cn/',
    'qoder': 'https://qoder.com/',
    'openai': 'https://openai.com/',
    'anthropic': 'https://www.anthropic.com/',
    'gemini': 'https://geminicli.com/',
    'qwen': 'https://qwen.ai/',
    'kimi': 'https://www.kimi.com/',
    'zhipu': 'https://bigmodel.cn/',
    'deepseek': 'https://www.deepseek.com/',
    'ollama': 'https://ollama.com/',
    'lmstudio': 'https://lmstudio.ai/',
    'doubao': 'https://www.doubao.com/',
    'volcengine': 'https://www.volcengine.com/',
    'qianwen': 'https://www.qianwen.com/',
    'minimax': 'https://www.minimax.io/',
    'siliconflow': 'https://siliconflow.cn/',
    'openrouter': 'https://openrouter.ai/',
    'groq': 'https://groq.com/',
    'mistral': 'https://mistral.ai/',
    'together': 'https://www.together.ai/',
    'xai': 'https://x.ai/',
    'github': 'https://github.com/',
    'cursor': 'https://cursor.com/',
    'windsurf': 'https://windsurf.com/',
    'augment': 'https://www.augmentcode.com/',
    'tabnine': 'https://www.tabnine.com/',
    'zed': 'https://zed.dev/',
    'antigravity': 'https://antigravity.google/',
    'manus': 'https://manus.im/',
    'iflow': 'https://iflow.cn/',
    'perplexity': 'https://www.perplexity.ai/',
    'nvidia': 'https://www.nvidia.com/',
    'modelscope': 'https://modelscope.cn/',
    'tencent': 'https://cloud.tencent.com/',
    'baidu': 'https://qianfan.cloud.baidu.com/',
    'spark': 'https://xinghuo.xfyun.cn/',
    'coze': 'https://www.coze.cn/',
    'copilot': 'https://copilot.microsoft.com/',
    'codebuddy': 'https://www.codebuddy.cn/',
}

class Icons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'link' and 'icon' in attrs.get('rel', '').lower() and attrs.get('href'):
            self.links.append(attrs['href'])

def fetch(url):
    proc = subprocess.run(['curl.exe', '--compressed', '-L', '--fail', '--silent', '--show-error', '--max-time', '18', '--max-filesize', '3000000', '-A', 'Mozilla/5.0', url], capture_output=True, timeout=22)
    return proc.stdout if proc.returncode == 0 else b''

def image_type(data):
    if data.startswith(b'\x89PNG'): return '.png'
    if data.startswith(b'\x00\x00\x01\x00'): return '.ico'
    if data.startswith(b'\xff\xd8\xff'): return '.jpg'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP': return '.webp'
    if b'<svg' in data[:1000]: return '.svg'
    return None

def collect(item):
    brand, site = item
    parser = Icons()
    try:
        parser.feed(fetch(site).decode('utf-8', 'replace'))
        candidates = parser.links + ['/favicon.ico', '/favicon.png', '/favicon.svg']
        for path in dict.fromkeys(candidates):
            if path.startswith('data:'): continue
            url = urljoin(site, path)
            data = fetch(url)
            ext = image_type(data)
            if not ext: continue
            if ext == '.svg' and any(x in data.lower() for x in (b'<script', b'<foreignobject', b'javascript:')): continue
            name = brand + ext
            (OUT / name).write_bytes(data)
            return brand, {'file': name, 'site': site, 'source': url, 'sha256': hashlib.sha256(data).hexdigest(), 'checkedAt': '2026-12-18'}
        return brand, {'site': site, 'fallback': True}
    except Exception as exc:
        return brand, {'site': site, 'fallback': True, 'error': type(exc).__name__}

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        for brand, record in pool.map(collect, BRANDS.items()):
            manifest[brand] = record
            print(brand + ': ' + record.get('file', 'text fallback'), flush=True)
    (OUT / 'sources.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    (OUT / 'NOTICE.txt').write_text('Product logos are trademarks of their respective owners. Icons are obtained from the official product websites listed in sources.json, and bundled solely to identify the corresponding integrations. No endorsement is implied.\n', encoding='utf-8')

if __name__ == '__main__':
    main()
