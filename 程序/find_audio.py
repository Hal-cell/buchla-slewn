"""Print the ALSA capture hardware PCM of the card's PCM2900C on Linux."""
import argparse
from pathlib import Path


def locate(root=Path("/sys/class/sound"), usb_port=None):
    candidates = []
    for pcm in sorted(root.glob("pcmC*D*c")):
        card, dev = pcm.name[4:-1].split("D")
        for node in pcm.resolve().parents:
            if not (node / "idVendor").is_file():
                continue
            vidpid = [(node / field).read_text().strip().lower() for field in ("idVendor", "idProduct")]
            if vidpid == ["08bb", "29c0"] and (usb_port is None or node.name == usb_port):
                candidates.append((node.name, f"hw:{int(card)},{int(dev)}"))
            break
    if len(candidates) != 1:
        raise ValueError(f"Expected one TI PCM2900C capture endpoint. Matches: {candidates}. Select --usb-port if needed.")
    return candidates[0][1]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--usb-port", help="Linux USB topology identifier, e.g. 1-1.2")
    options = parser.parse_args()
    try:
        print(locate(usb_port=options.usb_port))
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
