# Enclosure design

Copyright 2026 Adrian Davis. SPDX-License-Identifier: CERN-OHL-P-2.0.
The editable sources for [Rev D](cad/AMP2150A_Enclosure_RevD.scad) and [Rev C](cad/AMP2150A_Enclosure_RevC.scad) are the preferred form for modifications.

A two-part vented snap-fit case for a 90 × 90 mm amplifier PCB. The RJ45 connector faces outwards through the removable lid, and the speaker lead leaves through a side-loading notch in the seam. The PCB used for the prototype is marked AMP2105A_1V2; verify your board revision and measurements.

<img src="images/mounted-on-speaker.jpg" alt="The narrow case on the back of a TH200X speaker" width="380">

## Which version to print

| | Rev D, recommended | Rev C |
| --- | --- | --- |
| Size | **96 × 110 × 38.7 mm** | 118 × 112 × 38.7 mm |
| Board sits on | Pins in the shell | Pins in the lid |
| Ethernet jack | Supported from behind | Held by the board only |
| Speaker lead | Leaves through one end, tied down inside | Runs down a side gutter |
| Side clearance | 0.6 mm each side of the board | Roomier |

Print both parts of the same version. Rev D parts do not fit Rev C parts.

## Rev D downloads

![Rev D shell and lid](images/rev-d-parts.png)

| File | Purpose |
| --- | --- |
| [Speaker mounting shell, Rev D](stl/Speaker_Mount_Shell_RevD.stl) | Back half with board pins, jack supports and cable tie anchors |
| [RJ45 lid, Rev D](stl/RJ45_Lid_RevD.stl) | Front half with the Ethernet opening and four snap fingers |
| [Recess fit frame](stl/Recess_Fit_Frame.stl) | Thin outline to try in the speaker before printing the shell |
| [RJ45 fit gauge](stl/RJ45_Fit_Gauge.stl) | Opening test piece, the same for both versions |
| [OpenSCAD source, Rev D](cad/AMP2150A_Enclosure_RevD.scad) | Parametric model |

## Rev C downloads

| File | Purpose |
| --- | --- |
| [RJ45 lid, Rev C](stl/RJ45_Lid_RevC.stl) | Removable panel with four snap fingers and 2.5 mm locating pins |
| [Speaker mounting shell, Rev B/C](stl/Speaker_Mount_Shell.stl) | Vented enclosure with flat back and cable tie anchors |
| [Clip test lid](stl/Clip_Test_Lid.stl) | Latch test |
| [Clip test shell](stl/Clip_Test_Shell.stl) | Matching release-window test |
| [OpenSCAD source, Rev C](cad/AMP2150A_Enclosure_RevC.scad) | Parametric model for all printable parts |

If you already printed Rev B, only the RJ45 lid needs replacing for Rev C.

## Dimensions

| Parameter | Value |
| --- | --- |
| PCB | 90 × 90 mm, 4 mm corner hole inset, assumed 1.6 mm thickness |
| PCB mounting holes (measured) | 2.8 mm |
| Locating pins | 2.5 mm, 0.3 mm tip chamfer |
| RJ45 body (measured) | 16.2 × 16.8 mm; height about 12.8–12.9 mm |
| RJ45 opening | 17.1 × 17.7 mm |
| Max measured component height | 17.6 mm; 3.5 mm nominal free space |
| Wall / face / floor | 2.4 / 2.6 / 3.0 mm |
| Cable seam notch | 7.4 mm for nominal 6.2 mm cable OD; verify cable |
| Cable-tie anchor tunnel | 4.6 mm, suitable starting point for 2.5–3.6 mm wide ties |
| Back edge, Rev D | 2 mm bevel, to clear rounded corners in a speaker recess |

## Printing

Print the fit frame and gauge first. Put the bevelled side of the frame against the floor of the recess. If it sits flat, the case will too.

Recommended starting point: PETG, 0.4 mm nozzle, 0.20 mm layers, 4 walls, 5 top/bottom layers and 20–30% infill. Disable fuzzy skin. Print each main part with its broad outside face against the bed, as exported. Inspect the slicer preview for vent bridges and use local supports only if needed; keep latch windows clear.

Deburr openings gently. Check the PCB drops onto all four pins without forcing; the support shoulders must only contact the mounting-hole annuli.

## Assembly, Rev D

1. Disconnect PoE and speaker connections before assembly or servicing.
2. Verify the board manufacturer's output pinout, impedance and power ratings before connecting the speaker lead.
3. Lower the PCB onto the four pins in the shell, with the RJ45 jack facing out. Check that no component or solder joint touches the supports. Look closely at the middle post behind the jack, which sits between its solder pins with about 1.7 mm to the nearest joint.
4. Secure the lead to the two tie anchors without crushing it, then lay it in the notch at the end of the shell. Leave slack at the PCB connector.
5. Press the lid on until all four clips engage. Check the lead isn't pinched.
6. To open, de-energise and use a small flat screwdriver through the release windows at the two ends, pushing the clips gently inward while separating the seam.

On Rev C, the PCB goes onto the lid's pins instead. The lead runs along the side gutter to the notch.

## Mounting on a speaker

The photographed case is held on with 3M Dual Lock tape. Place it with the lead facing the speaker's input, and leave room in front for the network plug, which sticks straight out. Keep the vents as clear as you can.

**Do not rely on tape or adhesive alone for suspended or overhead installations.** Use suitably rated mechanical secondary retention and check the applicable speaker, fire containment and installation requirements.

## Safety and limitations

This is an indoor vented prototype, not IP, flame, plenum or commercial safety certified. Check component clearance, insulation, wiring and temperature at maximum expected continuous load and ambient temperature. A snug recess covers the side vents, so test the temperature there on a long run. PETG is not inherently flame retardant. The cable ties are not certified strain relief; verify that speaker cable pulling does not load the PCB connector and use suitable protection against chafing.

Thermal performance, clip endurance and mechanical loads have not been measured on any version, and the Rev C pin fit has not been checked separately. Verify all dimensions with your board and printer before production.

## Earlier prototype

<img src="images/prototype-front.jpg" alt="The earlier, wider prototype from the front" width="380">

More pictures of the wider version: [side view](images/prototype-side.jpg), [CAD overview](images/enclosure-preview.jpg) and [print orientation](images/print-orientation.jpg).

## Modify

Open a SCAD file in OpenSCAD, select a `part`, render (F6), then export STL. Rev D has `lid`, `shell` and `cavity_gauge` (the fit frame). Rev C has `lid`, `shell`, `port_gauge`, `clip_test_lid` and `clip_test_shell`. `assembly` and `exploded` are inspection views only. Change the named dimensions instead of scaling the finished STLs. See the [change log](CHANGELOG.md).
