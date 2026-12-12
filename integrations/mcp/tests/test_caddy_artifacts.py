"""Run the deployed Caddy snippet in isolation to verify capability-token handling."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener


class CaddyArtifactTests(unittest.TestCase):
    @unittest.skipUnless(Path('/home/ubuntu/.local/bin/caddy').is_file(), 'Caddy is not installed')
    def test_token_is_forwarded_privately_and_absent_from_access_and_error_logs(self):
        class Upstream(BaseHTTPRequestHandler):
            def do_GET(self):
                body=json.dumps({'path':self.path,'authorization':self.headers.get('Authorization')}).encode()
                self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            def log_message(self,*args): pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Upstream)
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); access=root/'access.log'; config=root/'Caddyfile'
            reserve=socket.socket();reserve.bind(('127.0.0.1',0));port=reserve.getsockname()[1];reserve.close()
            mcp_root=Path(__file__).resolve().parents[1]
            source=(mcp_root/'deploy/Caddyfile').read_text()
            source=source.replace('crawl4ai.moukaeritai.work {',f'http://127.0.0.1:{port} {{')
            source=source.replace('127.0.0.1:8784',f'127.0.0.1:{server.server_port}')
            source=source.replace('/home/ubuntu/caddy/logs/crawl4ai-access.log',str(access))
            source=source.replace('/data/crawl4ai/codex/local-enhancements/integrations/mcp',str(mcp_root))
            redaction=mcp_root/'deploy/caddy-log-redaction.caddy'
            config.write_text('{\n admin off\n auto_https off\n import '+str(redaction)+'\n}\n'+source)
            env={**os.environ,'XDG_DATA_HOME':str(root/'data'),'XDG_CONFIG_HOME':str(root/'config')}
            process=subprocess.Popen(['/home/ubuntu/.local/bin/caddy','run','--config',str(config),'--adapter','caddyfile'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
            opener=build_opener(ProxyHandler({})); token='fixture-capability-token-not-a-real-secret'
            try:
                deadline=time.monotonic()+5
                while True:
                    try:
                        with opener.open(f'http://127.0.0.1:{port}/',timeout=1) as response: response.read()
                        break
                    except (URLError,ConnectionError):
                        if time.monotonic()>deadline: raise
                        time.sleep(0.02)
                url=f'http://127.0.0.1:{port}/artifacts/fixture-id?token={token}'
                with opener.open(url,timeout=2) as response: value=json.load(response)
                self.assertEqual(value,{'path':'/artifacts/fixture-id','authorization':'Bearer '+token})
                server.shutdown();server.server_close();worker.join(timeout=2)
                with self.assertRaises(HTTPError) as caught: opener.open(url,timeout=3)
                self.assertEqual(caught.exception.code,502)
            finally:
                process.terminate();stdout,stderr=process.communicate(timeout=5)
                if worker.is_alive(): server.shutdown();server.server_close();worker.join(timeout=2)
            self.assertTrue(access.exists())
            self.assertNotIn('/artifacts/',access.read_text())
            self.assertNotIn(token,access.read_text()+stdout+stderr)
            self.assertIn('connection refused',stderr)


if __name__=='__main__': unittest.main()
