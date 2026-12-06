# Disc labels

**Tools → Print Disc Label...** lays an image out on a disc and prints it, either
straight onto a printable disc in a printer's CD/DVD tray or onto a sheet of round
paper labels. Exact Audio Copy has no such feature; this is OpenAudioCopy's own.

## Images

The window offers the album's own artwork (front cover first, then the back) and
pictures of the disc itself from MusicBrainz's Cover Art Archive (images typed
"Medium"), looked up for the album's MusicBrainz releases. **Search Again** looks
again; with **Work offline** selected only cached answers are used. **Image
File...** adds a PNG, JPEG or BMP of your own. Each image is offered once.

A picture of a disc is usually a photo or scan: square, with a background, and not
quite centred. Choosing one finds the disc in it automatically, and **Find Disc in
Photo** does so again after other changes. The disc is found by the circle its edge
draws: the photo is reduced to about 190 pixels, its strongest edges vote for the
centres of the circles they could lie on, and the best supported circle at least a
quarter of the shorter side across is taken. A picture without a clear circle
reports that no disc was found.

## Layout

The preview shows the label to scale on the disc, or on its sheet. Drag to move the
image and scroll to zoom; **Zoom** and **Rotation** do the same by number, and
**Reset** returns to the image's own placing. At zoom 1 the image's shorter side,
or the disc found in a photo, spans the 120 mm disc.

- **Printable area.** Disc tray printers print a ring: from 22 mm on hub-printable
  discs, from 41 mm on standard ones, out to 118 mm. A paper label prints whole,
  round its own hole, as its sheet template gives them. Dashed lines mark the ring's edges; nothing outside it is
  printed. **Background** fills the ring where the image does not reach.
- **Colour.** Brightness, contrast and saturation, for printers that print dark or
  dull.
- **Text.** The album and artist, editable, set round the top of the disc inside
  its printable edge. Font, size (in millimetres, so it prints the same at any
  scale) and colour.

## Printing

**Print on** chooses a disc tray printer or a label sheet template (see below). **Print...** opens the system print dialog for the chosen
printer, where a disc tray printer's CD/DVD tray and media are selected. On a disc
tray the disc is printed at the centre of the page the printer's driver offers for
it. On a sheet the label goes on the chosen label: the preview marks labels already
printed on as used and selects the next free one; **New Sheet** starts a fresh
sheet. A sheet whose labels sit slightly elsewhere than its template says is
corrected with the alignment.

Printers rarely print exactly where asked, disc trays least of all. **Alignment...**
prints a test page, a cross with millimetre marks at the label's centre. Laid on
the disc or sheet, it shows how far off the print lands; that distance is entered
and saved for the printer and what it prints on, and every later print moves by it.

**Export...** saves the label as a PNG at 600 dpi, transparent outside the printable
ring, or as a PDF the size of a disc, for printing elsewhere.

The target, media, printer, alignments and used labels are remembered.

## Label sheet templates

Each label sheet is a template: a small JSON file saying where its labels lie.
OpenAudioCopy ships these, in `src/openaudiocopy/core/labels/sheets/`:

| Template | Labels | Measured from |
| --- | --- | --- |
| HERMA 4460, 5115, 8624 | A4, 2 × Ø 116 mm, 18.5 mm hole | HERMA's punch template 4460_SV |
| Label sheet, A4, 2 labels | A4, 2 × Ø 117 mm, 41 mm hole | A typical layout |
| Label sheet, Letter, 2 labels | Letter, 2 × Ø 117 mm, 41 mm hole | A typical layout |

A sheet not in the list can be added without a new version of OpenAudioCopy:
**Templates...** opens the folder `label-sheets` beside the settings file, and every
`.json` file in it is offered too, after the built-in templates. The file name,
in lowercase letters, digits, `-`, `_` or `.`, names the template:

```json
{
  "name": "HERMA 4460, 5115, 8624 (A4, 2 × Ø 116 mm)",
  "page": [210.0, 297.0],
  "label": {"diameter": 116.0, "hole": 18.5},
  "centres": [[105.0, 74.5], [105.0, 222.5]],
  "products": ["HERMA 4460", "HERMA 5115", "HERMA 8624"],
  "source": "HERMA punch template 4460_SV."
}
```

All lengths are millimetres. `page` is the sheet's width and height; `label` the
label's outer diameter and the diameter of its hole; `centres` the centre of each
label, measured from the sheet's top left corner, in the order labels are used.
`products` and `source` may be left out. Manufacturers publish the measurements
in their punch or Word templates: the margins and gaps around the labels, from
which each centre follows. A template whose labels leave the page, overlap, or
leave no ring round the hole is refused, and the window names the file and the
reason.

To have a sheet built in, send its template, or its product number and a link to
the manufacturer's punch template, with an issue.

## Virtual workspace

Each virtual album's first edition has a disc picture in the Cover Art Archive
responses, so the search, finding the disc, the layout, export and printing (to a
PDF through the print dialog) all work without a printer or an internet connection.
Real printing on a disc tray or a label sheet has not yet been checked on hardware.
