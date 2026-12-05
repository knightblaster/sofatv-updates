"""Remote-friendly entry to LibreELEC's existing ConnMan network configuration.

The OS owns saved Wi-Fi credentials, scanning and reconnection. This app does
not run another network daemon or copy the wireless passphrase into userdata.
"""
NETWORK_SETTINGS='RunScript(service.libreelec.settings)'


def open_network_settings(dialog, execute, recording_busy=False):
    if recording_busy:
        dialog.ok('Recording is due',
                  'A recording is active or due within ten minutes. Finish or cancel it before changing networks.')
        return False
    if not dialog.ok('Connect Wi-Fi or Ethernet',
        'In LibreELEC settings:[CR]'
        '1. Network → Wireless Networks → Active: ON.[CR]'
        '2. Set Wireless Regulatory Domain to Philippines (PH), or your actual country.[CR]'
        '3. Connections → choose your Wi-Fi name → Connect → enter its password.[CR][CR]'
        'Ethernet works automatically when plugged in. Saved Wi-Fi reconnects on startup. '
        'Press Back to return to SofaTV; its phone setup address appears once connected.'):
        return False
    execute(NETWORK_SETTINGS)
    return True
