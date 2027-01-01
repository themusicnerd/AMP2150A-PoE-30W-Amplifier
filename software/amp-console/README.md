# Amp Console

A Windows and Mac app for tuning loudspeakers driven by the AMP2105A_1V2 board. Each board takes one Dante or AES67 feed and drives one speaker with up to 30 W, so the app works in speakers: one name, one signal path and one output level for each.

![The Tune screen](../images/tune.png)

## Before you start

**This is a test version. Do not rely on it for a show or an installation.**

- **Turn the source down before a speaker starts or restarts.** A board with no saved tuning starts at 0 dB and stays there. With a saved tuning, the board also reports 0 dB for about the first 11 seconds. One amp came back at its saved level with no loud noise after a real power cut, but that is one test.
- **After a power cut, Dante inputs 2 to 8 may stay off** until the app is opened and puts the input mix back. Dante 1 comes back by itself.
- A tuning saved with a version before 0.1.1 can come back silent after a power cut. Use **Send and save…** once more with the new version.
- **Test at a low level.** Start at −30 dB and protect your speaker and your hearing.
- **Do not rely on the limiter or compressor to protect a speaker.** Both worked in listening checks on an amp, but the levels at which they act have not been measured.
- The automatic EQ range, the quiet-listening lift and the retry after a failed send have not been tried on a real amp either.
- The apps are not signed. Windows and macOS both warn you the first time, as described below.
- It has been tried on boards with the FS2105SE amplifier chip, revision FFC1, in single-output (PBTL) mode. It refuses to send a tuning to other chips.
- Use it on a private network only. The board's web login and control protocols are not encrypted.

## Install

Download the file for your computer from the [Releases page](https://github.com/themusicnerd/AMP2150A-PoE-30W-Amplifier/releases).

### Windows

1. Download `amp-console-windows.exe` and run it. There is no installer.
2. If Windows shows **Windows protected your PC**, choose **More info**, then **Run anyway**.
3. If Windows Firewall asks, allow the app on private networks.

It needs the Microsoft Edge WebView2 Runtime, which Windows 11 already has.

### Mac

It needs macOS 14 or later. Choose `amp-console-mac-arm64.zip` for Apple silicon (M1 or newer) or `amp-console-mac-x86_64.zip` for Intel.

1. Unzip it and move **Amp Console** to Applications.
2. Open it once. macOS blocks it, because it is not signed with an Apple Developer ID.
3. Open **System Settings > Privacy & Security** and choose **Open Anyway**.
4. Allow **Local Network** when macOS asks, or the app finds no speakers.
5. macOS asks for the **Microphone** at the first sweep, which then records silence. Allow it and run the sweep again.

macOS can ask for these again after an update.

## The screens

| Screen | What it is for |
| --- | --- |
| **Tune** | The signal path. Select a block to edit it: Input, FIR, EQ, Dynamics, Limiter, Output, Clip. |
| **Measure** | Sweep the speaker with a measurement microphone or a phone and turn the result into EQ. |
| **Speakers** | Every speaker in one table: status, output level, clock, faults and whether its tuning is up to date. |
| **Setup** | Board settings: audio format, network, Dolby / PTP, and hardware details. |

![The Measure screen](../images/measure.png)

Speakers that announce themselves appear under **Found on the network**. You can add others by IP address.

## Tune a speaker

1. Pick the speaker on the left.
2. Load a preset or edit the blocks. The EQ presets change only the EQ. On the EQ graph, drag a number to set frequency and gain, and scroll or Shift-drag to set Q.
3. Press **Send**. The app saves a backup, writes the settings, reads them back and only then resumes the audio. If anything does not match, it restores the backup and leaves the output off.
4. Use **Listen** to compare with a block bypassed.
5. Press **Send and save…** to keep the tuning in the board's memory, so it loads by itself after a power cut. The present output level is saved with it. Keep the speaker powered until it finishes.

**Send** alone is lost when the board loses power. **Output level** and **Mute** act straight away, and sending a tuning never changes the output level.

**Copy** takes the current tuning. **Paste to…** sends it to other speakers, leaving out the output level unless you tick it.

## Dante inputs and outputs

- **Input block:** sets how many Dante channels the board receives and mixes them, each with its own gain and delay. Four inputs at 0 dB clip if they all reach full scale together. The board forgets this mix when it restarts, and the app puts it back while it is open.
- **Output block:** can send two channels back to the network. **MIXER OUT** is the mix before processing and **SPEAKER OUT** is the signal after it. Unplug the speaker before switching them on or off, because the board may restart.

## Measure a speaker

1. On **Measure**, set **Play through** to **The speaker, over AES67**, then press **Start network source**.
2. In Dante Controller, connect **Amplifier Console - Test Source** to a free input of the speaker.
3. Choose your measurement microphone and load its calibration file, or choose **Phone microphone** and scan the QR code. The phone must be on the same network. Its browser warns that the connection isn't private, because your computer makes its own certificate.
4. Stop anything else playing, then press **Run sweep**.
5. Choose a **Target curve**, set **Correct above** and **Correct below** to the range the speaker can really play, then press **Use as EQ** and **Send**.

**Quiet listening** lifts the bass for low levels. Switch it off for louder use.

A phone is fine for comparing speakers. For absolute correction, use a measurement microphone.

Phones connect on TCP port 8741. Nothing listens until **Phone microphone** is selected, the QR code works for one phone, and the sound goes to your computer only.

## Known limits

- **FIR:** the FS2105SE stores 128 FIR taps but does not appear to run them. Test filters read back correctly and made no audible difference. **Match with EQ bands** recreates a filter's level response, not its phase.
- The board does not report signal level, gain reduction, impedance or whether a speaker is connected.
- **More > Read speaker memory** restarts the board.
- Speakers and presets are not shared between computers. Use **More** to export and import them.

Your speakers, presets and backups stay on your computer, in `%LOCALAPPDATA%\StartWebcast\AmpConsole` on Windows and `~/Library/Application Support/StartWebcast/AmpConsole` on a Mac.

## Build it yourself

You need Python 3.13. On Windows, from this folder:

```powershell
python -m pip install -r requirements.txt
.\build-windows.ps1
```

On a Mac:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./build-mac.sh .venv/bin/python
```

Run `python -m unittest discover -p "test_*.py"` for the tests. They use a simulated amplifier.

## Licence

The source is under the [MIT licence](../LICENSE). The apps also contain open-source packages with their own licences, listed in the `THIRD-PARTY-LICENCES` files beside each release.

Dante is a trademark of Audinate. Other product names belong to their owners. This project is not affiliated with Audinate, Audiocom or FourSemi.
