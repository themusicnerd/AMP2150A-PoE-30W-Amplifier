# AMP2150A PoE 30W Amplifier

Turn a passive loudspeaker into a Dante / AES67 network speaker with one Ethernet cable. This project has two parts for a 30 W Power over Ethernet amplifier board:

- **[Amp Console](#amp-console)**, a Windows and Mac app for tuning, measuring and monitoring the speakers.
- **[A 3D-printed case](#3d-printed-case)** that needs no screws and fits on the back of a speaker.

![Amp Console showing the signal path and EQ for one speaker](software/images/tune.png)

## Amp Console

- **Tune** each speaker with 15 bands of EQ, a compressor, a limiter and presets, all laid out as one signal path.
- **Measure** a speaker with a measurement microphone or your phone, then turn the result into EQ.
- **Copy** a tuning to other speakers, and see every speaker's status in one table.
- **Save** the tuning in the amplifier, so it loads by itself after a power cut.
- **Mix** up to eight Dante inputs, and send the mix and the processed signal back to the network.

### Measure and correct

![The Measure screen with a sweep result and the correction range](software/images/measure.png)

### Watch every speaker

![The Speakers screen listing four speakers with their status, level and tuning](software/images/speakers.png)

There is a [light mode](software/images/tune-light.png) too. The screenshots use example speakers and a simulated measurement.

### Get the app

Download it for Windows, Apple silicon Macs or Intel Macs from the [Releases page](https://github.com/themusicnerd/AMP2150A-PoE-30W-Amplifier/releases), then follow the [user guide](software/amp-console/README.md).

**It is an early test version, so do not rely on it for a show or an installation.** Read [Before you start](software/amp-console/README.md#before-you-start) first, because an amplifier with no saved tuning starts at full level.

## 3D-printed case

<img src="enclosure/images/mounted-on-speaker.jpg" alt="The narrow printed case on the back of a TH200X speaker, with one network cable plugged in and a short lead to the speaker input" width="420">

This is the narrow case on the back of an old Acoustic Technologies TH200X speaker, held on with 3M Dual Lock tape. One network cable brings in power and audio, and a short lead goes to the speaker's own input.

**Rev D is the one to print.** It measures 96 × 110 × 38.7 mm.

- The two parts snap together without screws, and the vents run around all four sides.
- The board drops onto four pins in the back half.
- Posts behind the Ethernet jack take the push when you plug in a cable.
- The speaker lead is tied down inside and leaves through one end.

![The two printed parts of Rev D: the back shell and the lid](enclosure/images/rev-d-parts.png)

| Print file | What it is |
| --- | --- |
| [Shell](enclosure/stl/Speaker_Mount_Shell_RevD.stl) | Back half, which fixes to the speaker |
| [Lid](enclosure/stl/RJ45_Lid_RevD.stl) | Front half with the Ethernet opening |
| [Fit frame](enclosure/stl/Recess_Fit_Frame.stl) | Thin outline to try in your speaker first |

The [case guide](enclosure/README.md) has print settings, assembly steps, the editable design and the wider Rev C.

Tape alone is not enough for a speaker that hangs overhead. Add a mechanical safety fixing there.

## Which board it fits

Both parts were made with a 90 × 90 mm board marked **AMP2105A_1V2**. The project is named AMP2150A, so check the marking and measurements on your own board before you print or connect anything.

This is an experimental project, not a certified product. Check temperature, wiring and electrical safety in your own setup.

## Licences

The case is under CERN-OHL-P-2.0 and the software is under MIT. See [licensing](LICENSE.md). Contributions are welcome through issues and pull requests.

This is an independent project, not affiliated with Audinate, Audiocom, FourSemi or Acoustic Technologies. Dante is a trademark of Audinate. Other product names belong to their owners.
