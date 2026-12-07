# SPDX-License-Identifier: GPL-3.0-only
"""D-Bus facade for the long-running Huawei Share service."""
import asyncio
import json
import signal
import threading

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
import gi
gi.require_version('GLib', '2.0')
from gi.repository import GLib

from .service import API_VERSION, SERVICE_VERSION, HuaweiService

BUS_NAME = 'io.github.octopustank.HuaweiShare'
OBJECT_PATH = '/io/github/octopustank/HuaweiShare'
INTERFACE = 'io.github.octopustank.HuaweiShare'


class HuaweiDBusService(dbus.service.Object):
    def __init__(self, bus_name, service):
        super().__init__(bus_name, OBJECT_PATH)
        self.service = service
        service.set_event_sink(self._schedule_event)

    def _schedule_event(self, name, payload):
        GLib.idle_add(self._emit_event, name, payload)

    def _emit_event(self, name, payload):
        data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        getattr(self, name)(data)
        return False

    @dbus.service.method(INTERFACE, in_signature='', out_signature='s')
    def GetVersion(self):
        return json.dumps({'api_version': API_VERSION, 'service_version': SERVICE_VERSION,
                           'backend': 'huawei'}, separators=(',', ':'))

    @dbus.service.method(INTERFACE, in_signature='', out_signature='s')
    def GetState(self):
        return json.dumps(self.service.get_state(), ensure_ascii=False, separators=(',', ':'))

    @dbus.service.method(INTERFACE, in_signature='s', out_signature='b')
    def SetPresence(self, payload):
        try:
            value = json.loads(payload)
            mode = value.get('mode', 'trusted')
            seconds = int(value.get('seconds', 0) or 0)
            future = asyncio.run_coroutine_threadsafe(
                self.service.set_presence(mode, seconds), self.service._loop)
            future.result(timeout=10)
            return True
        except Exception:
            return False

    @dbus.service.method(INTERFACE, in_signature='', out_signature='s')
    def ListTrusted(self):
        return json.dumps(self.service.list_trusted(), ensure_ascii=False, separators=(',', ':'))

    @dbus.service.method(INTERFACE, in_signature='s', out_signature='b')
    def RemoveTrusted(self, identifier):
        try:
            return self.service.remove_trusted(identifier)
        except Exception:
            return False

    @dbus.service.method(INTERFACE, in_signature='', out_signature='i')
    def ClearTrusted(self):
        try:
            return self.service.clear_trusted()
        except Exception:
            return 0

    @dbus.service.method(INTERFACE, in_signature='s', out_signature='b')
    def SetReceiveFolder(self, folder):
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.service.set_receive_folder(folder), self.service._loop)
            return future.result(timeout=30)
        except Exception:
            return False

    @dbus.service.method(INTERFACE, in_signature='s', out_signature='s')
    def RequestSend(self, uris_json):
        try:
            return json.dumps({'id': self.service.request_send(json.loads(uris_json))},
                              separators=(',', ':'))
        except Exception as error:
            return json.dumps({'error': str(error)})

    @dbus.service.method(INTERFACE, in_signature='s', out_signature='s')
    def SendFiles(self, payload_json):
        try:
            value = json.loads(payload_json)
            return self.service.begin_send(value.get('uris', []), value.get('peer_id', ''),
                                          value.get('request_id'), value.get('send_as_file'))
        except Exception as error:
            return json.dumps({'error': str(error)})

    @dbus.service.method(INTERFACE, in_signature='s', out_signature='b')
    def RespondApproval(self, payload_json):
        try:
            value = json.loads(payload_json)
            return self.service.respond_approval(value.get('id', ''), value.get('action', 'reject'))
        except Exception:
            return False

    @dbus.service.signal(INTERFACE, signature='s')
    def StateChanged(self, payload):
        pass

    @dbus.service.signal(INTERFACE, signature='s')
    def SendRequested(self, payload):
        pass

    @dbus.service.signal(INTERFACE, signature='s')
    def ApprovalRequested(self, payload):
        pass

    @dbus.service.signal(INTERFACE, signature='s')
    def TransferFinished(self, payload):
        pass


def run_daemon(config):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    service = HuaweiService(config)
    ready = threading.Event()
    failure = []

    def service_thread():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(service.start())
            ready.set()
            loop.run_forever()
        except BaseException as error:
            failure.append(error)
            ready.set()

    thread = threading.Thread(target=service_thread, daemon=True)
    thread.start()
    ready.wait()
    if failure:
        raise failure[0]

    DBusGMainLoop(set_as_default=True)
    try:
        bus = dbus.SessionBus()
        bus_name = dbus.service.BusName(BUS_NAME, bus=bus)
        facade = HuaweiDBusService(bus_name, service)
    except Exception:
        asyncio.run_coroutine_threadsafe(service.stop(), loop).result(timeout=10)
        loop.call_soon_threadsafe(loop.stop)
        raise

    main_loop = GLib.MainLoop()
    stopping = False

    def stop(*_args):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        try:
            asyncio.run_coroutine_threadsafe(service.stop(), loop).result(timeout=10)
        except Exception:
            pass
        loop.call_soon_threadsafe(loop.stop)
        main_loop.quit()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        main_loop.run()
    finally:
        if not stopping:
            stop()
        facade.remove_from_connection()
        thread.join(timeout=5)
