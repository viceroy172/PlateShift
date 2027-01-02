# PlateShift user manual

PlateShift takes a 3MF project made for someone else's printer and makes a copy set up for
yours. This manual starts with a first conversion, then covers one job at a time. You can
stop after the first section and come back when you need the rest.

It describes PlateShift 0.18 on Windows. On a Mac or Linux nearly everything is the same;
the differences are pointed out.

**Contents**

- [Convert your first project](#convert-your-first-project)
- [Choose colours and filaments](#choose-colours-and-filaments)
- [Fit more colours than your printer holds](#fit-more-colours-than-your-printer-holds)
- [Print only some of the plates](#print-only-some-of-the-plates)
- [Change the names in a design](#change-the-names-in-a-design)
- [Decide whose settings to use](#decide-whose-settings-to-use)
- [Check the print before you start it](#check-the-print-before-you-start-it)
- [Send it to your printer and watch it](#send-it-to-your-printer-and-watch-it)
- [Convert many projects at once](#convert-many-projects-at-once)
- [Make a colour print from a picture](#make-a-colour-print-from-a-picture)
- [Match colour prints to your own filaments](#match-colour-prints-to-your-own-filaments)
- [Set PlateShift up the way you work](#set-plateshift-up-the-way-you-work)
- [When something goes wrong](#when-something-goes-wrong)
- [What PlateShift does online](#what-plateshift-does-online)

## Convert your first project

**Before you start,** you need:

- PlateShift. The [README](../README.md#windows) says how to start it on Windows, Mac and Linux.
- A slicer with your printer added to it. PlateShift reads your printer's settings from there.

| Your printer | Slicer |
|---|---|
| Flashforge | Flash Studio or OrcaSlicer |
| Creality | OrcaSlicer or Creality Print |
| Snapmaker U1, Elegoo Centauri Carbon | OrcaSlicer 2.5 or later |

- A 3MF **project** from MakerWorld, Printables or Creality Cloud. An STL file, or a 3MF that
  holds only a model, has no print settings to convert.

**Then:**

1. Open PlateShift and choose your printer's brand and model beside **Target printer**. It's
   remembered for next time.
2. Drop the 3MF on the window, or click **Choose 3MF files…**. (Dropping on the window works on
   Windows only. On a Mac you can drop files on the Dock icon; on Linux use the button.)
3. Look over the panel that appears: the project's picture, its colours, and the filament each one
   will use. The choices already made are usually fine.
4. Tick **Test slice** if it's offered. It takes a little longer and proves the copy works.
5. Click **Convert**.

![A project open in PlateShift, with its colours on the left and the filaments on the right](../screenshots/file_selected.png)

The copy is saved beside the original, with your printer in its name: `Model.3mf` becomes
`Model - C5P.3mf`. The original is never changed.

6. Open the copy in your slicer and print as usual. If you chose a slicer under **Then open in**,
   it opens by itself. If you open it yourself, use **File → Open Project**. Importing it as a
   model loses the converted settings.

**My printer isn't in the list.** Click **Add printer…** and pick its brand and model. Any printer
your slicers have profiles for can be added. If a colour unit such as an AMS, CFS or MMU feeds its one
nozzle, say how many colours it holds.

## Choose colours and filaments

The panel's left side lists the project's colours. The number beside each is the toolhead (or slot)
it will print from. The right side lists your toolheads and the filament preset each one uses.

- **Move a colour** by changing its number. Two colours with the same number print in one filament.
- **Pick a filament** from the list beside a toolhead. Your own presets are there too. PlateShift
  remembers your choice for that printer and offers it first next time.
- **Find one quickly** by typing in the open list: "silk" jumps to *Generic PLA Silk*. Type the same
  letter again to step through the matches.
- **Match your spool's colour** by clicking a toolhead's colour. This changes what the slicer
  shows, not what gets printed.

## Fit more colours than your printer holds

When a project has more colours than your printer, PlateShift starts by merging the closest ones. There
are two ways to keep more of them:

- **One file per plate.** If each plate uses few enough colours on its own, converting them
  separately keeps every colour. PlateShift offers **Use one file per plate** when that would help.
- **Pause to swap filament.** In a layered sign or bookmark, some colours never print at the same
  height, so they can share a toolhead. Tick **Pause to swap filament instead of merging colours**. The
  print stops where the next colour starts, and you change the spool and carry on. You have to be at the
  printer for it.

![The pause to swap filament option ticked for a five-colour sign](../screenshots/pause_swap.png)

> **Creator 5 and 5 Pro:** this works on the OpenCreator firmware. When the print pauses, cut the old
> filament where it enters the toolhead, pull it out, push the new one in until it stops, and resume.
> The printer flushes the old colour by itself. Leave the pause off if your printer runs Flashforge's
> own firmware, where it hasn't been tested.

The load sheet saved beside the copy lists every swap and the height it comes at.

## Print only some of the plates

A project with several plates has a tick for each one. Untick the ones you don't want, and the rest are
renumbered from 1. Click the picture to see each plate large, with its own **Convert this plate** tick.

Tick **One file per plate** to save each plate as its own project.

## Change the names in a design

If the designer used Bambu Studio's text tool, the names appear under **Text in this design**.

![Four name signs, each name in a box to type a new one in](../screenshots/change_names.png)

1. Click a name and type the new one. **Tab** moves to the next name, plate by plate.
2. Choose the size beside **New text is**:

| Choice | Good for |
|---|---|
| **The same size letters** | Names that stand on their own or lie on a base |
| **Smaller if it's wider than the old text** | Names that must stay within a border |
| **As wide as the old text** | Names held up only by their two ends, as in many ornaments |

3. Click **Convert** and check the result in your slicer. Make sure a short name still touches the
   parts that hold it up.

**If the font is missing,** PlateShift tells you which one it needs. Either click **Choose the font
file…** and pick its `.ttf` file, or click **Get it from Google Fonts…**, which asks before it goes online.
A font is refused if it doesn't draw the old name exactly as the design has it, so the lettering won't
quietly change.

**If the names aren't listed,** the letters are probably ordinary shapes, which can't be retyped. For
MakerWorld models with a **Customize** button, type the name on MakerWorld before you download. Text
that's curved around a surface or painted by hand stays as it is.

## Decide whose settings to use

Three sets of settings meet in every conversion: the designer's, your printer's and your own.
**Print profile** decides which wins.

| You want | Do this |
|---|---|
| The print as the designer meant it | Leave **Print profile** on *Automatic*. The designer's layer height, walls, infill and supports are kept. |
| Your own profile | Pick it from the list; yours are marked *yours*. |
| Your profile, but the designer's walls, infill and supports | Pick your profile, then tick **Keep the designer's layer height, walls, infill, supports…** |
| The designer's speeds too | Tick **Keep the designer's print speeds**. They're held to your printer's top speed. |

Some models only print well with the designer's settings, for example supports under an overhang. If a
print or a test slice fails with your own profile, try *Automatic*.

To see what happened to every setting, click **Settings…** in the results window.

## Check the print before you start it

Tick **Test slice** before you convert. PlateShift slices the copy in the background and reports:

- whether it slices, and the reason if it doesn't
- the print time and the filament it needs
- what the filament costs

![The results window after a conversion](../screenshots/results.png)

**To get the cost right,** click the ⚙ beside a filament and type what you pay per kg. PlateShift
remembers it for that preset.

**For a multi-colour print,** a load sheet is saved beside the copy. It's a short text file that says
which filament goes in each toolhead. Print it, or keep it open at the printer.

The test slice uses Flash Studio or OrcaSlicer. Creality Print can't do it, so for a Creality printer you
need OrcaSlicer as well. For the K2 series and SparkX i7, use OrcaSlicer 2.5.5 or later. The K1C 2025, K1 Max 2025
and SparkX i8 can't be test sliced; check those in your slicer.

## Send it to your printer and watch it

PlateShift can send the print over your own network to a Flashforge Creator 5, AD5X or Adventurer 5M, and to
Creality's K1, K1C, K1 SE, K1 Max, K2 series and SparkX i7 on their standard firmware. For other printers, print from your slicer.

1. After converting, click **Send to printer…** in the results window.
2. Type the printer's address. It's on the printer's screen, under network settings.
3. For a Flashforge on its own firmware, add the serial number (under About) and the check code
   (where LAN mode is switched on). If Flash Studio already knows the printer, they're filled in for you.
   On OpenCreator you only need the address.
4. On a Flashforge, check the **Filaments** list. Each colour is matched to the closest filament loaded,
   and you can change any of them.
5. To start straight away, check the bed is clear and tick **Start printing now**. Otherwise the file
   waits on the printer until you start it there.
6. Click **Send**.

After that, the **Printer** tab appears whenever the printer is on. It shows the temperatures, progress and time left,
and the camera if your printer's is supported. You can pause, resume or cancel from there, and you get a
notification when the print ends. The camera works on the Flashforge printers above and Creality's K1 family.

![The Printer tab, with the camera beside the printer's screen](../screenshots/printer_tab.png)

If a Flashforge's camera stays blank, close Flash Studio and the phone app. The printer only shows it to a
few viewers at once.

## Convert many projects at once

Choose the printer and print profile first, and tick the test slice if you want one. Then drop several files, a
folder or a zip on the window. They convert straight away, with colours matched automatically. The results window
lists each file, with its own **Settings…** button. **Stop** ends the run early.

**Convert again** on the Convert tab repeats the last run. Change the printer or print profile first, and you get
the same projects for that one without choosing them again. If some files failed, you can redo only those.

## Make a colour print from a picture

A photo or drawing can become a flat print, about 1.2 mm thick, in many colours from only four filaments. The
printer has to hold all four at once.

1. Click **Or make a colour print from a picture…** on the Convert tab.
2. Choose a PNG, JPG or GIF.
3. Pick a set under **Colours**. It says which four filaments to use, and the colours are only right with
   the brand it names, or with your own [calibrated set](#match-colour-prints-to-your-own-filaments).
4. Set the width. For photos, tick **Mix neighbouring colours**.
5. Compare the picture with **How it should print**, then click **Make colour print**.
6. Load the filaments in the toolheads listed under **Load**.

Expect the darkest areas to come out deep grey, because there's no black in the mix. On a printer with one nozzle, every
layer needs several filament swaps, so the print is slow and wastes filament.

## Match colour prints to your own filaments

If your brand isn't in the list, PlateShift can measure the filaments you have. You need to do it only once for
each set of four, and one of them must be white.

1. Load the filaments and open **Options → Calibrate colours…**.
2. Check that the colours shown match what's loaded, then **Send to the printer**, or **Save the card…** and print it
   yourself.
3. Photograph the printed card from straight above, in daylight and without flash, with the whole card in view.
4. Go to step 2 in the window, choose the photo and click the four dark corner marks.
5. Give the set a name and click **Save colours**. Colour prints then offer it first.

## Set PlateShift up the way you work

These are on the **Options** tab:

| Option | What it does for you |
|---|---|
| **Open new 3MF downloads in PlateShift while it's open** | A project you download from MakerWorld appears ready to convert. |
| **Add to Open with** | Right-click a 3MF and choose PlateShift. Your usual app for 3MF files doesn't change. On a Mac it's already there. |
| **Edit…** beside a printer | Saves its address, so the Printer tab appears without sending something first. |
| **Tell me when a print finishes…** | A notification when a print ends, is cancelled or hits an error, while PlateShift is open. On to begin with. |
| **Save a load sheet beside each converted file** | On to begin with. Switch it off if you don't use them. |
| **Check once a day for a new version** | Off until you switch it on. It tells you about a new version and never installs one. |

PlateShift can also run from the command line, which is handy for scripts. The
[README](../README.md#use-it) has examples.

## When something goes wrong

| What you see | What to do |
|---|---|
| Your computer warns about PlateShift the first time | It isn't code-signed yet. On Windows choose **More info → Run anyway**. For a Mac, see the [README](../README.md#macos). |
| The printer's profiles weren't found | Add the printer in your slicer, then click **Check again**. If they're kept somewhere unusual, use **Choose the profiles folder…**. |
| "Already set up for" your printer | The file is already a converted copy. Open it in your slicer. |
| An object is too big for the bed | The warning gives the scale that would fit. Scale it in your slicer. |
| No room for the prime tower | Move an object or the tower in your slicer, or print fewer things at once. |
| The test slice failed | Read the reason in the results window. If you used your own print profile, try *Automatic*. |
| A name now runs into another object | Use a shorter name or smaller text, or move it in your slicer. |
| The converted settings are missing in the slicer | Open the copy with **File → Open Project**, not by importing it. |
| The printer isn't answering | Check it's on and on the same network, and that its address hasn't changed. **Change address…** is on the Printer tab. |

**Still stuck?** Click **Report a problem…** in the results window or on the **About** tab. It puts your last
project, the log, version details and your PlateShift settings (without printer addresses) in a zip, and opens a
GitHub page where you can attach it. The page is public, so don't attach a project you'd rather keep private. Nothing is sent until you do it yourself.

Always check the first layer and the supports in your slicer before a large print.

## What PlateShift does online

Converting needs no internet, and your projects are never uploaded. PlateShift goes online only for:

- **a new version check**, once a day if you switch it on, or when you click **Check now**
- **a missing font**, after asking you each time; only the font's name is sent

It also opens your browser for things like a problem report or a web search for a font. It talks to your
printer over your own network when you've given its address.
