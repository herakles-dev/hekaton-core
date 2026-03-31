#!/usr/bin/env python3
"""Execute code on a remote Jupyter kernel via WebSocket.

Usage:
    python3 jupyter_exec.py --base URL --token TOKEN --code "print('hello')"
    python3 jupyter_exec.py --base URL --token TOKEN --file script.py
"""
import argparse, json, ssl, uuid, time, sys
import requests, urllib3
from websocket import create_connection

urllib3.disable_warnings()


def execute(rest_base: str, token: str, code: str, timeout: int = 60) -> str:
    ws_base = rest_base.replace("https://", "wss://").replace("http://", "ws://")

    # Create fresh kernel
    r = requests.post(f'{rest_base}/api/kernels?token={token}',
                      json={"name": "python3"}, verify=False, timeout=30)
    r.raise_for_status()
    kid = r.json()['id']

    ws = create_connection(f'{ws_base}/api/kernels/{kid}/channels?token={token}',
                           sslopt={'cert_reqs': ssl.CERT_NONE}, timeout=timeout)
    time.sleep(3)

    # Drain startup messages
    ws.settimeout(2)
    try:
        while True:
            ws.recv()
    except:
        pass
    ws.settimeout(timeout)

    msg_id = str(uuid.uuid4())
    execute_msg = {
        'header': {'msg_id': msg_id, 'msg_type': 'execute_request',
                   'username': '', 'session': msg_id, 'version': '5.3'},
        'parent_header': {},
        'metadata': {},
        'content': {'code': code, 'silent': False, 'store_history': False,
                    'user_expressions': {}, 'allow_stdin': False, 'stop_on_error': True},
        'buffers': [],
        'channel': 'shell'
    }

    ws.send(json.dumps(execute_msg))

    output = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            ws.settimeout(min(10, deadline - time.time()))
            resp = json.loads(ws.recv())
            mt = resp.get('msg_type')
            if mt == 'stream':
                output.append(resp['content']['text'])
            elif mt == 'error':
                output.append('ERROR: ' + resp['content']['evalue'])
                break
            elif mt == 'execute_reply':
                break
        except:
            continue

    ws.close()

    # Shut down kernel to avoid accumulation
    try:
        requests.delete(f'{rest_base}/api/kernels/{kid}?token={token}', verify=False, timeout=10)
    except:
        pass

    return ''.join(output)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--base', required=True, help='Jupyter REST base URL')
    p.add_argument('--token', required=True, help='Jupyter token')
    p.add_argument('--code', help='Python code to execute')
    p.add_argument('--file', help='Python file to execute')
    p.add_argument('--timeout', type=int, default=60)
    args = p.parse_args()

    if args.file:
        with open(args.file) as f:
            code = f.read()
    elif args.code:
        code = args.code
    else:
        code = sys.stdin.read()

    result = execute(args.base, args.token, code, args.timeout)
    print(result)


if __name__ == '__main__':
    main()
