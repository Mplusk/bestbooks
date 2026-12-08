"""Exercise SIGINT through Docker's init with an in-flight executor task.

This uses only synthetic work and the already-built runtime image; it does not
start BookFactory, connect to a network, or contact a model provider.
"""

import json
import subprocess
import time
import uuid


PROGRAM = r'''
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time

stopping = Event()

def evaluation():
    print("SYNTHETIC_CASE_STARTED", flush=True)
    if not stopping.wait(12):
        return
    time.sleep(0.25)
    print("SYNTHETIC_CASE_FINISHED", flush=True)

with ThreadPoolExecutor(max_workers=2) as pool:
    pool.submit(evaluation)
    try:
        print("SYNTHETIC_MAIN_WAITING", flush=True)
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        print("SYNTHETIC_STOP_RECEIVED", flush=True)
        stopping.set()
        raise
'''


def docker(*args, check=True, timeout=20):
    return subprocess.run(['docker', *args], check=check, timeout=timeout,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def main():
    name = 'bookfactory-scheduler-stop-' + uuid.uuid4().hex
    try:
        docker('run', '-d', '--name', name, '--init', '--network', 'none',
               '--entrypoint', 'python', 'bestbooks-app:ci', '-u', '-c', PROGRAM)
        deadline = time.monotonic() + 10
        logs = ''
        while time.monotonic() < deadline:
            logs = docker('logs', name).stdout
            if 'SYNTHETIC_CASE_STARTED' in logs and 'SYNTHETIC_MAIN_WAITING' in logs:
                break
            time.sleep(0.1)
        if ('SYNTHETIC_CASE_STARTED' not in logs or 'SYNTHETIC_MAIN_WAITING' not in logs
            or 'SYNTHETIC_CASE_FINISHED' in logs):
            raise AssertionError('The synthetic task was not in flight before SIGINT')

        docker('stop', '--signal', 'SIGINT', '--time', '10', name, timeout=15)
        state = json.loads(docker('inspect', '--format', '{{json .State}}', name).stdout)
        logs = docker('logs', name).stdout
        if (state.get('Running') or state.get('OOMKilled') or state.get('ExitCode') not in (0, 130)
            or 'SYNTHETIC_STOP_RECEIVED' not in logs or 'SYNTHETIC_CASE_FINISHED' not in logs
            or logs.index('SYNTHETIC_STOP_RECEIVED') > logs.index('SYNTHETIC_CASE_FINISHED')):
            raise AssertionError('Scheduler did not finish in-flight executor work before shutdown')
        print('Docker init forwarded SIGINT and the in-flight synthetic task completed')
    finally:
        # This exact randomly named test container is the only cleanup target.
        docker('rm', '-f', name, check=False)


if __name__ == '__main__':
    main()
