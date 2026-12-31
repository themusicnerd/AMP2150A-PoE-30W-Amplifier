The first public test version of Amp Console, for tuning and monitoring loudspeakers driven by the AMP2105A_1V2 PoE Dante board. **It is not ready for shows or installations.**

| Your computer | Download |
| --- | --- |
| Windows | `amp-console-windows.exe` |
| Mac with Apple silicon (M1 or newer), macOS 14 or later | `amp-console-mac-arm64.zip` |
| Mac with Intel, macOS 14 or later | `amp-console-mac-x86_64.zip` |

**Before you use it**

- **Turn the source down before a speaker starts or restarts.** A board with no saved tuning starts at 0 dB and stays there. With a saved tuning, the board also reports 0 dB for about the first 11 seconds. One amp came back at its saved level with no loud noise after a real power cut, but that is one test.
- **After a power cut, Dante inputs 2 to 8 may stay off** until the app is opened and puts the input mix back. Dante 1 comes back by itself.
- **Do not rely on the limiter or compressor to protect a speaker.** Both worked in listening checks on an amp, but the levels at which they act have not been measured.
- **Also not tried on a real amp:** the automatic EQ range, the quiet-listening bass lift and the retry after a failed send. The 128-tap FIR has made no audible difference on this board.
- **The apps are not signed.** On Windows, choose **More info**, then **Run anyway**. On a Mac, open the app once, then choose **Open Anyway** in System Settings > Privacy & Security, and allow **Local Network** when asked.
- It only sends tunings to the FS2105SE amplifier chip, revision FFC1.

See the [user guide](https://github.com/themusicnerd/AMP2150A-PoE-30W-Amplifier/blob/main/software/amp-console/README.md). The source is under the MIT licence, and the `THIRD-PARTY-LICENCES` files list the licences of the packages inside the apps.
