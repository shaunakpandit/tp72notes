"""Reading files off a TP-7 on Linux, whichever USB mode it is in.

In normal mode the TP-7 is a USB audio/MIDI device with no file access. A Teenage Engineering SysEx message makes it
re-enumerate as an MTP device, with the same USB ids. It leaves MTP mode by itself once a session closes, and opening one
session per file knocks it out early, so everything is read in a single session.
Protocol: https://github.com/totocaster/tp7/blob/main/docs/tp7-handshake.md
"""

import ctypes
import ctypes.util
import os
import select
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_uint8, c_uint16, c_uint32, c_uint64, c_void_p
from pathlib import Path

VENDOR_ID, PRODUCT_ID = 0x2367, 0x0019
USB_DEVICES = Path("/sys/bus/usb/devices")
USB_AUDIO_CLASS = "01"

IDENTITY_REQUEST = bytes.fromhex("f07e7f0601f7")
TE_MANUFACTURER = bytes.fromhex("002076")
GREET, MODE = 0x01, 0x04
MTP_PAYLOAD, OLD_FIRMWARE_MTP_PAYLOAD = bytes([1, 3]), bytes([1, 2])
STATUS_OK, STATUS_BAD_REQUEST = 0, 3

SWITCH_TIMEOUT = 30
REENUMERATION_TIMEOUT = 12
REPLY_TIMEOUT = 2
# Longer than the gap while the TP-7 re-enumerates between modes, so a mode change isn't taken for an unplug.
UNPLUGGED_AFTER = 20


class DeviceError(Exception):
    pass


def read_attribute(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:  # the device went away mid-read
        return ""


def find_usb() -> Path | None:
    ids = (f"{VENDOR_ID:04x}", f"{PRODUCT_ID:04x}")
    return next(
        (
            path
            for path in USB_DEVICES.glob("*")
            if (read_attribute(path / "idVendor"), read_attribute(path / "idProduct")) == ids
        ),
        None,
    )


def in_mtp_mode(usb: Path) -> bool:
    classes = {read_attribute(path) for path in usb.glob("*:*/bInterfaceClass")} - {""}
    return bool(classes) and USB_AUDIO_CLASS not in classes


def midi_node(usb: Path) -> Path | None:
    return next((Path("/dev/snd") / path.name for path in usb.glob("*:*/sound/card*/midiC*D*")), None)


def te_request(device_id: int, request_id: int, command: int, payload: bytes = b"") -> bytes:
    # SysEx carries 7-bit bytes; TE prefixes each group of 7 with their high bits, which are 0 for these payloads.
    packed = b"\0" + payload if payload else b""
    return b"\xf0" + TE_MANUFACTURER + bytes([device_id, 0x40, 0x60, request_id, command]) + packed + b"\xf7"


def read_sysex(node: int, prefix: bytes) -> bytes:
    """The next SysEx message starting with prefix. Clock and active-sensing bytes may land anywhere in the stream."""
    deadline = time.monotonic() + REPLY_TIMEOUT
    buffer = b""
    while (remaining := deadline - time.monotonic()) > 0:
        if not select.select([node], [], [], remaining)[0]:
            break
        buffer += bytes(byte for byte in os.read(node, 1024) if byte < 0xF8)
        while b"\xf7" in buffer:
            message, buffer = buffer.split(b"\xf7", 1)
            message = message[message.rfind(b"\xf0") :]
            if message.startswith(prefix):
                return message
    raise DeviceError("the TP-7 didn't answer over MIDI")


def send_mtp_switch(node: int) -> None:
    os.write(node, IDENTITY_REQUEST)
    device_id = read_sysex(node, b"\xf0\x7e")[2]

    def request(request_id: int, command: int, payload: bytes = b"") -> int:
        os.write(node, te_request(device_id, request_id, command, payload))
        reply = read_sysex(node, b"\xf0" + TE_MANUFACTURER + bytes([device_id, 0x40, 0x20, request_id, command]))
        return reply[9]

    request(1, GREET)
    status = request(2, MODE, MTP_PAYLOAD)
    if status == STATUS_BAD_REQUEST:
        status = request(3, MODE, OLD_FIRMWARE_MTP_PAYLOAD)
    if status != STATUS_OK:
        raise DeviceError(f"the TP-7 refused to enter MTP mode (status {status})")


def wait_for_mtp_mode(seconds: float) -> bool:
    """Whether the TP-7 shows up in MTP mode, with permission to use it, within the given time."""
    deadline = time.monotonic() + seconds
    while True:
        usb = find_usb()
        if usb and in_mtp_mode(usb):
            bus, number = (int(read_attribute(usb / name) or 0) for name in ("busnum", "devnum"))
            if os.access(f"/dev/bus/usb/{bus:03}/{number:03}", os.R_OK | os.W_OK):
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def ensure_mtp_mode() -> None:
    """Returns once the TP-7 is ready in MTP mode, switching it if needed. Raises DeviceError if that takes too long."""
    deadline = time.monotonic() + SWITCH_TIMEOUT
    problem = ""
    while time.monotonic() < deadline:
        if wait_for_mtp_mode(0):
            return
        usb = find_usb()
        node = midi_node(usb) if usb else None
        if not usb:
            problem = "TP-7 not found; is it plugged in and switched on?"
        elif in_mtp_mode(usb):
            problem = "no permission to open the TP-7 (see the udev rules in nix/module.nix)"
        elif not node:
            problem = "the TP-7 is in normal mode and has no MIDI port to switch it with"
        else:
            try:
                descriptor = os.open(node, os.O_RDWR | os.O_NONBLOCK)
                try:
                    send_mtp_switch(descriptor)
                finally:
                    os.close(descriptor)
                # Leave it alone while it re-enumerates instead of sending the switch again.
                if wait_for_mtp_mode(REENUMERATION_TIMEOUT):
                    return
                problem = "the TP-7 accepted the switch to MTP mode but never showed up in it"
            # Expected while the device settles: udev hasn't set permissions yet, or it is already re-enumerating.
            except (OSError, DeviceError) as error:
                problem = str(error)
        time.sleep(0.5)
    raise DeviceError(problem)


def wait_until_unplugged() -> None:
    absent_since = None
    while absent_since is None or time.monotonic() - absent_since < UNPLUGGED_AFTER:
        absent_since = None if find_usb() else absent_since or time.monotonic()
        time.sleep(1)


# libmtp 1.1 structs, from libmtp.h.


class RawDevice(ctypes.Structure):
    _fields_ = [
        ("vendor", c_char_p),
        ("vendor_id", c_uint16),
        ("product", c_char_p),
        ("product_id", c_uint16),
        ("device_flags", c_uint32),
        ("bus_location", c_uint32),
        ("devnum", c_uint8),
    ]


class MtpFile(ctypes.Structure):
    pass


MtpFile._fields_ = [
    ("item_id", c_uint32),
    ("parent_id", c_uint32),
    ("storage_id", c_uint32),
    ("filename", c_char_p),
    ("filesize", c_uint64),
    ("modificationdate", c_long),
    ("filetype", c_int),
    ("next", POINTER(MtpFile)),
]


class Storage(ctypes.Structure):
    pass


Storage._fields_ = [
    ("id", c_uint32),
    ("StorageType", c_uint16),
    ("FilesystemType", c_uint16),
    ("AccessCapability", c_uint16),
    ("MaxCapacity", c_uint64),
    ("FreeSpaceInBytes", c_uint64),
    ("FreeSpaceInObjects", c_uint64),
    ("StorageDescription", c_char_p),
    ("VolumeIdentifier", c_char_p),
    ("next", POINTER(Storage)),
]


class Device(ctypes.Structure):
    """Only the leading fields; always used through a pointer."""

    _fields_ = [
        ("object_bitsize", c_uint8),
        ("params", c_void_p),
        ("usbinfo", c_void_p),
        ("storage", POINTER(Storage)),
    ]


class Error(ctypes.Structure):
    _fields_ = [("errornumber", c_int), ("error_text", c_char_p), ("next", c_void_p)]


FOLDER = 0
ROOT = 0xFFFFFFFF


def load_libmtp() -> ctypes.CDLL:
    # The Nix package sets TP72NOTES_LIBMTP; find_library covers other systems.
    library = ctypes.CDLL(os.environ.get("TP72NOTES_LIBMTP") or ctypes.util.find_library("mtp") or "libmtp.so.9")
    library.LIBMTP_Detect_Raw_Devices.argtypes = [POINTER(POINTER(RawDevice)), POINTER(c_int)]
    library.LIBMTP_Open_Raw_Device_Uncached.argtypes = [POINTER(RawDevice)]
    library.LIBMTP_Open_Raw_Device_Uncached.restype = POINTER(Device)
    library.LIBMTP_Release_Device.argtypes = [POINTER(Device)]
    library.LIBMTP_Get_Errorstack.argtypes = [POINTER(Device)]
    library.LIBMTP_Get_Errorstack.restype = POINTER(Error)
    library.LIBMTP_Clear_Errorstack.argtypes = [POINTER(Device)]
    library.LIBMTP_Get_Files_And_Folders.argtypes = [POINTER(Device), c_uint32, c_uint32]
    library.LIBMTP_Get_Files_And_Folders.restype = POINTER(MtpFile)
    library.LIBMTP_destroy_file_t.argtypes = [POINTER(MtpFile)]
    library.LIBMTP_Get_File_To_File.argtypes = [POINTER(Device), c_uint32, c_char_p, c_void_p, c_void_p]
    library.LIBMTP_Init()
    return library


class Session:
    def __init__(self, library: ctypes.CDLL, handle: "ctypes._Pointer[Device]"):
        self.library, self.handle = library, handle

    def error(self) -> str:
        stack = self.library.LIBMTP_Get_Errorstack(self.handle)
        return (stack.contents.error_text or b"").decode(errors="replace").strip() if stack else ""

    def list_files(self) -> dict[str, tuple[int, int]]:
        """Relative path -> (object id, size) for every file on the device."""
        files = {}
        storage = self.handle.contents.storage
        if not storage:
            raise DeviceError(f"the TP-7 reported no storage: {self.error()}")
        while storage:
            files |= self.list_folder(storage.contents.id, ROOT, "")
            storage = storage.contents.next
        return files

    def list_folder(self, storage_id: int, parent: int, prefix: str) -> dict[str, tuple[int, int]]:
        files, folders = {}, {}
        self.library.LIBMTP_Clear_Errorstack(self.handle)
        entry = self.library.LIBMTP_Get_Files_And_Folders(self.handle, storage_id, parent)
        # libmtp returns NULL for an empty folder and for a failed read; only the latter leaves an error behind.
        if not entry and self.error():
            raise DeviceError(f"listing /{prefix} failed: {self.error()}")
        while entry:
            item = entry.contents
            path = prefix + item.filename.decode(errors="replace")
            if item.filetype == FOLDER:
                folders[path] = item.item_id
            else:
                files[path] = (item.item_id, item.filesize)
            # item.next is a view into the entry, not a copy: without the cast it would be read after the entry is freed.
            following = ctypes.cast(item.next, POINTER(MtpFile))
            self.library.LIBMTP_destroy_file_t(entry)
            entry = following
        for path, item_id in folders.items():
            files |= self.list_folder(storage_id, item_id, path + "/")
        return files

    def download(self, item_id: int, size: int, target: Path) -> None:
        failed = self.library.LIBMTP_Get_File_To_File(self.handle, item_id, os.fsencode(target), None, None)
        if failed or not target.exists() or target.stat().st_size != size:
            raise DeviceError(f"copying {target.name} was cut off: {self.error()}")


@contextmanager
def mtp_session() -> Iterator[Session]:
    """One MTP session with the TP-7, switching it to MTP mode first if needed."""
    ensure_mtp_mode()
    library = load_libmtp()
    devices, count = POINTER(RawDevice)(), c_int()
    library.LIBMTP_Detect_Raw_Devices(byref(devices), byref(count))
    raw = next(
        (
            devices[index]
            for index in range(count.value)
            if (devices[index].vendor_id, devices[index].product_id) == (VENDOR_ID, PRODUCT_ID)
        ),
        None,
    )
    handle = library.LIBMTP_Open_Raw_Device_Uncached(byref(raw)) if raw else None
    if not handle:
        raise DeviceError("the TP-7 is in MTP mode but wouldn't open a session")
    try:
        yield Session(library, handle)
    finally:
        library.LIBMTP_Release_Device(handle)
