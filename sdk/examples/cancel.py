"""Run with PYTHONPATH=python python3 examples/cancel.py."""
from threading import Timer
from dormer import DormerError, Session


def main():
    with Session() as kit, kit.open('about:blank') as tab:
        # Linux ignores a cancel, so there this ends with timeout.
        slow = kit.start('preview_evaluate', tabId=tab.id, timeoutMs=1000,
                         expression='new Promise(done => setTimeout(done, 60000))')
        Timer(.1, slow.cancel).start()
        try:
            slow.result()
        except DormerError as error:
            print(error.code)
        for event in tab.call('preview_events')['events']:
            print(event['type'])


if __name__ == '__main__':
    main()
