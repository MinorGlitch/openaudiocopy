# Metadata, artwork and output naming

The metadata toolbar groups two native buttons: the provider icon opens
**Get CD Information**, and the adjacent chevron selects a provider. The chevron
has its own full-height, 24-pixel-wide hit area and a small original SVG. Both
buttons use the same native drawing as the other transport controls.
The icon changes with the provider selection. The
toolbar, settings and setup wizard use the same saved provider choice.
MusicBrainz, Local library, AccurateRip metadata, CUETools DB, GNUDB and GD3 are
available. Six original SVGs match the application's icon family.

Clicking the toolbar's provider icon opens the dialog and immediately queries the
selected source. The dialog has no duplicate provider selector or Search button;
its title identifies the source. Local library searches saved records, while an
online provider searches that provider even when local records exist. Local library
never makes a metadata network request. Candidates stay staged until Apply, which
updates the loaded CD and its local database record together. The review preserves
existing edits by default and supports individual changes or **Use all proposed
values**. Lookup never changes disc geometry or verification results.

Matching releases appear in a sortable table with album, artist, date, country,
label/catalogue, format, disc number and edition information when available.
Multiple results require a selection before Apply or artwork lookup is enabled;
a single result opens for review automatically. Sorting retains the chosen
candidate's identity. Its complete track list and barcode are shown above the
field review, including tracks whose metadata already matches.

Each release/disc candidate keeps a separate dialog-local draft of proposed text,
checked fields, cover listings, previewed artwork and the artwork checkbox.
Switching results or clearing and restoring selection retains these choices,
including unfinished text. Reopening the dialog starts fresh drafts.
Browsing results never updates the library; Apply validates and saves.

## The library follows the loaded CD

The loaded CD's library entry always holds its current CD information. Every
change is saved to it a moment later, in the background, whichever window or
command made it: the album fields and track list, Edit CD Information,
extended information, lyrics, numbering, the cover, pasted or transformed
titles, Clear Actual CD Information, and applying a lookup. A pending change is
saved before another disc is loaded and when OpenAudioCopy closes, so a disc
inserted again shows what you last saw, cover included, without a network
request. A CD nobody entered information for gets no entry; the first piece of
information creates it, and later changes update that same entry. When several
saved editions share the CD's table of contents and none was chosen, the first
change creates a new edition rather than overwriting one. Ripping adds its
checksums to the entry. A save that fails is reported in the status bar and
tried again on the next change.

Disc number and total are nullable in presentation state and extraction naming,
as they are in the native library. Their controls display **Unknown** for absent
values. Loading a partial record replaces the entire number/total pair, so a
known disc 2 with unknown total never inherits a false total of 1. When both are
known, number cannot exceed total. Unknown values produce empty naming tokens
and omitted output tags, including removal of stale inherited number tags.
Compilation status, category and first-track numbering retain display defaults
until supplied or edited; native snapshots keep untouched defaults unknown.
Deliberately returning a field to its default still counts as an edit.

**Continue from last track number** starts the loaded disc one number after the
previous disc's final displayed audio track. For example, a six-track disc starting
at 10 leaves 16 as the next disc's starting number. Extraction is not required.
Repeated clicks on the same disc keep that starting number; checking or sorting
tracks does not change it. Editing **First track number** updates the number
remembered for the following disc.

The table, output filename tokens and track tags use the same numbering offset.
Physical track identities, selection, CUE track identities and verification stay
based on the original disc. The final number is saved across application sessions,
with separate history for the normal and virtual workspaces. Continuation is
unavailable without a preceding disc, during workspace work, or when the next
number would exceed the first-track control's 65535 limit. A history read/write
failure disables the button and explains the failure in its tooltip; manual
numbering remains available.

This follows EAC's **Continue from last track number** command and the table
refresh after it: use a remembered number plus one, and derive display numbers
from physical numbers with one offset. EAC's bundled release notes also document
remembering the last CD's final number between sessions. OAC retains its
existing first-track range and uses the final physical audio track regardless of
table sorting.

Online MusicBrainz requests require a contact URL or email in the MusicBrainz
options (**Database Options → Metadata Provider → Show options of the selected
metadata provider**). A permanent project contact is deferred; none is built into
the application. Local lookup and **Work offline** work without one. Opening
the dialog can reuse fresh saved responses. A failed lookup offers Retry, which
requests an update when online. Offline lookup can use
older saved responses. Missing offline information and provider outages display
actionable messages; HTTP codes and response-cache terminology stay out of the UI.

## Editing the loaded CD's information

**Database → Edit Extended Track Information** (Alt+T) opens EAC's track chooser:
"Please select track", the disc's tracks, **Extended** and **OK**. The track
highlighted in the main window is preselected and **Extended** is the default
button, so Alt+T then Enter edits it at once. Double-clicking a track does the
same. The chooser stays open after each edit, so several tracks can be edited
in turn; tracks that already have extended information are shown in bold.

**Database → Clear Actual CD Information** (Shift+Del) asks first, as EAC does:
"All data of the actual CD will be deleted!" with a **Base name** field. OK
deletes the album and track information and names each track with the base name
and its number, such as "Track 01". The base name is remembered. What was read
from the disc itself stays: its layout, gaps, CRCs, UPC, ISRCs and first track
number. Cover art and the links to metadata providers are removed, since they
described the cleared release. The CD's library entry is cleared with it.
**Edit → Undo Clear CD Information** (Ctrl+Z) brings the information back,
and the entry with it, while the CD stays loaded; a different disc ends it.

## Internet Links

**Help → Internet Links** opens, in the browser, the services and encoders OAC
works with: AccurateRip, the CUETools Database, MusicBrainz, GNUDB, LRCLIB,
LAME, FLAC and Opus, and Exact Audio Copy, whose behaviour OAC follows. EAC's
submenu lists its own pages and encoders instead.

## Submit CD Information

**Database → Submit CD Information To Metadata Provider** (Alt+U) sends the
CD's information to the provider selected in the toolbar, as in EAC 1.8. It is
enabled only for a provider that takes CD information: GNUDB and MusicBrainz.
EAC 1.8's own providers take none, so its command stays disabled; OAC keeps
EAC's checks, question and wording for the providers that do.

**GNUDB** receives the information from OAC. First it is checked, with EAC's
reasons after "CD information incompatible with GNUDB":

- No music type selected: the category is not one of GNUDB's eleven.
- Incorrect CD artist name: empty, "Unknown", "Unknown Artist", OAC's own text
  for a disc without information, or containing " / ". EAC refuses any "/";
  OAC accepts names such as AC/DC, since only " / " separates the artist from
  the title in a record.
- Incorrect CD title name: empty, "Unknown Title" or OAC's placeholder.
- Problems with disc year: not a year from 1600 on. A full release date sends
  its year.
- Incorrect N. track title name: empty, or a default such as "Track 01".
- No valid CD: a record larger than 64,000 bytes.

Then OAC asks "Are you really sure to submit this CD to the selected metadata
provider, GNUDB?" and says that GNUDB publishes it at once. Work offline must be
off and a contact email set in GNUDB Options, which GNUDB requires as
`User-Email`. A window shows the status and GNUDB's answer, and can cancel.

OAC asks GNUDB for its current record of the disc in the chosen category: the
record the information was taken from, or otherwise one with the disc ID.
GNUDB asks clients to submit only changed information, so a record equal to
GNUDB's is refused. A changed record is sent as the next revision; a new one as
revision 0. The record is xmcd in UTF-8 with the track offsets, disc length,
revision, `# Submitted via: OpenAudioCopy <version>` and every keyword in
GNUDB's order. A data track's title is "Data". Values longer than one line
continue on lines of at most 256 characters. It is posted to
`https://gnudb.gnudb.org/~cddb/submit.cgi` with `Submit-Mode: submit`; GNUDB
has no test mode. Its quick answer is shown. GNUDB checks the record later and
emails a rejection to the contact address. Submissions bypass the response
cache.

**MusicBrainz** takes disc IDs only on its website. After asking, OAC opens
`https://musicbrainz.org/cdtoc/attach` with the disc ID, track count and TOC.
There the user signs in, chooses the release and submits the edit. If no
browser opens, the link is shown to copy.

GNUDB asks that a new client be registered before it is distributed, and that
its hello string carry the developer's contact address. OAC sends neither
registration nor a developer address yet; see
[GNUDB](#additional-providers).

## Database Options

**OAC → Database Options…** (F12) follows EAC 1.8's **freedb / Database
Options** sheet: pages **Metadata Provider**, **Proxy** and **Export**. EAC
captions the proxy page " AccurateRip meta ", a leftover; OAC calls it **Proxy**. As on the other option
sheets, edits on all three pages are staged: OK saves them together and Cancel
discards them.

### Metadata Provider

The page has EAC's **Selected metadata provider:** label and list, then the wide
**Show options of the selected metadata provider** button, then OAC's own **Work
offline** checkbox. The button opens a small dialog of that provider's own
settings, as EAC opens a metadata plugin's options window:

| Provider | Dialog | Settings |
| --- | --- | --- |
| MusicBrainz | MusicBrainz Options | Contact email or website, with the note that MusicBrainz requires it for online searches |
| CUETools DB | CUETools DB Options | Search: Normal, Quick or Thorough |
| GNUDB | GNUDB Options | Contact email, with the note that GNUDB requires it |
| GD3 | GD3 Options | Username and password, and **EAC compatibility mode** |

Local library and AccurateRip metadata have nothing to configure, so the button is
disabled for them. **Work offline** is disabled for Local library.

Inside the sheet, a provider dialog's OK stages its values with the rest of the
sheet; the sheet's OK saves them and its Cancel discards them. The main window's
provider menu, beside the lookup button, ends with a separator and **Show options
of the selected metadata provider…**, which opens the same dialog for the
selected provider. With no sheet open, that dialog's OK saves at once. The
configuration wizard uses the same provider page.

### Proxy

The page has EAC's six controls, without its stray spaces: **Use Proxy Server for
HTTP access**; **Proxy Server:** and **Port:** (1–65535); **Use authentication
for Proxy Server** (EAC spells it "authentification"); **Proxy username:** and
**Proxy password:**. Server, port and the authentication checkbox are enabled
only with the proxy on; username and password only with authentication on too.
OK refuses an enabled proxy without a server, a port typed into the server field,
or authentication without a username, as EAC's page refuses missing proxy
information and a missing username.

Every web request OAC makes uses the one shared `HttpxTransport`, which reads
the saved proxy for each request: metadata lookups for every online provider,
their cover art and Cover Art Archive images, AccurateRip disc and drive-offset
databases, CTDB verification and repair data, and GD3. OAC makes no update
checks or other web requests. The virtual workspace keeps its closed demo
transport and never uses the proxy.

OAC supports HTTP proxies. The connection to the proxy is plain HTTP: HTTP
requests are forwarded, and HTTPS requests tunnel with CONNECT, so TLS still runs
end to end to the service. Authentication is HTTP Basic, sent with every request
rather than after a challenge, as EAC sends it. TLS connections to the proxy
itself, SOCKS, Digest, NTLM and Negotiate are not supported. With the proxy off,
httpx's standard `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY`
environment variables still apply, as before.

**OAC saves the proxy password as plain text** in `current.cfg`. Named
profiles leave out the proxy and GD3 usernames and passwords, and loading one
keeps the account details already saved. This is a deliberate interim choice.
To keep it out of the file, leave the password empty. With authentication on and no saved
password, the first web request of a session opens **Proxy Authentication**,
modelled on EAC's prompt: "Please enter your proxy password", a **Proxy
password:** field, OK and Cancel. The entered password lasts until OAC exits and
is never saved. Requests made while the prompt is open share its answer. Cancel
fails the request before anything is sent, with a message that says so; the next
request asks again. (EAC's prompt has no Cancel and carries on with an empty
password.) When the proxy refuses the credentials with HTTP 407, the request fails
with that reason and an entered password is forgotten, so the next request asks
again.

### Export

**Construction of database export lines** holds a template with EAC's tokens.
The default is EAC's startup default, `%tracknr%;%artist%;%title%;%tracklen%`
(its `DatabaseExportLine` setting). Below it, the page lists the tokens in EAC's
order and wording:

| Token | Meaning | OAC's value |
| --- | --- | --- |
| `%title%` | Track title | Track title |
| `%artist%` | Track artist | Track artist, otherwise the CD artist |
| `%tracknr%` | Track number | Two-digit track number |
| `%tracklen%` | Track length | `h:mm:ss.cc`, hundredths rounded down, at most `1:40:00.00` as EAC clamps it |
| `%composer%` | Track composer | Track composer, otherwise the CD composer |
| `%albumtitle%` | CD title | Album title |
| `%albumartist%` | CD artist | Album artist |
| `%albumcomposer%` | CD composer | Album composer |
| `%albuminterpret%` | CD interpret | Album performer |
| `%year%` | Release year | Year |
| `%genre%` | ID3 music type | Genre |
| `%comment%` | CD Comment | Comment |
| `%numtracks%` | Total number of tracks on the CD | Number of saved audio tracks |
| `%addtracknum%` | Track number (continued from last CD) | Displayed number from **First track number**; otherwise the track number |
| `%cddbtype%` | freedb music type | freedb category |
| `%cddbid%` | freedb ID | See below |
| `%cdnumber%` | Number of the CD within a set | Disc number, empty when unknown |
| `%totalcds%` | Number of CDs in a set | Disc total, empty when unknown |
| `%trackcrc%` | CRC value for the track | See below |
| `%tab%` | Tabulator character | A tab |

Tokens ignore case, and `%%` writes a percent sign; EAC accepts both, though its
list omits `%%`. OAC does not support `%cdcode%`. OK rejects, like EAC's page,
an empty line, a line without any token, an unknown token or a stray `%`. The
line is limited to EAC's 250 characters.

For the loaded disc, `%cddbid%` is calculated from its full TOC, including any
data track. A saved disc gives the CDDB ID imported with an EAC record; otherwise
it is empty, because a saved record keeps only audio tracks, and a calculated ID
would be wrong for a disc with a data track. `%trackcrc%` is the library's copy
CRC for the track, from an OAC copy or an imported EAC Copy CRC, when exactly one
value is saved; different saved values, or none, leave it empty. The loaded disc
uses the saved record it came from, otherwise the one saved record with the same
TOC.

**Database → Export CD Information To** offers EAC's **Clipboard**, **Text
File…**, **DB Text File…**, **CDPLAYER.INI** and **.CDT File**, plus OAC's
**CSV File…**. **Export Whole Database To → CDPLAYER.INI** and **DB Text
File…** follow them, as in EAC's menu. Text File
keeps OAC's readable disc information; EAC's Text File is also a fixed readable
layout, not the template. DB Text File writes one templated line per track of
the loaded disc; Export Whole Database writes every saved disc, ordered by
artist and title as EAC reads its database. A DB Text File is UTF-16 little-endian with a byte-order mark and CRLF
line endings, without quoting or escaping, as EAC writes it. OAC replaces a line
break inside a value with a space, so that each track keeps one line; EAC writes
it unchanged. OAC does not truncate long values at EAC's length limits.

### CDPLAYER.INI

Windows CD Player kept the titles of the CDs it had seen in CDPLAYER.INI, one
section per disc. EAC reads and writes that file in the Windows folder, without
asking for a file; OAC does the same on Windows. Elsewhere the file is
`cdplayer.ini` in OAC's settings folder (Help → App Data → Settings), and the
virtual workspace keeps its own beside its library.

- **Database → Get CD Information From → CDPLAYER.INI** takes the disc's
  artist, title and track titles from its entry. The file has no track
  artists, so every listed track takes the disc artist, as EAC's filled record
  does. Without an entry, OAC says so and changes nothing.
- **Export CD Information To → CDPLAYER.INI** (Alt+I) and **Export Whole
  Database To → CDPLAYER.INI** write EAC's keys: `artist=`, `title=`,
  `numtracks=` (at most 99) and `0=`, `1=`, … for the track titles in TOC
  order. As Windows' own INI functions do, an existing section is
  updated key by key: other keys such as `order=` and `numplay=`, and stale
  track keys, stay. Other sections and lines are kept.

A section is named by the disc's Windows media identity in hexadecimal, without
leading zeros, as EAC writes it. The identity sums every track's start address
from the full TOC, packed as minute, second and frame bytes with the two-second
lead-in; a disc of one or two tracks also adds its first track's frame and its
length in frames. That rule comes from Wine's reimplementation of the Windows CD
audio driver; it has not been compared with a file written by EAC or by
Windows. A saved disc uses the value EAC stored when it was
imported from an EAC database; otherwise the value comes from its saved tracks,
which keep no data track.

The file keeps its encoding: UTF-16 with a byte-order mark, UTF-8, or ANSI
(Windows-1252). A new file is UTF-16, which the Windows profile functions read,
so no title is lost; an ANSI file becomes UTF-16 only when a title needs it. A
line break inside a value becomes a space.

### Lyrics

**Database → Get Lyrics From Metadata Provider** (Alt+Y) searches
[LRCLIB](https://lrclib.net), an open lyrics database with a public API, for
every track in turn. EAC 1.8 instead searched the web for pages of lyrics
sites and read those pages; OAC does not scrape sites.
As in EAC, a search leaves out parts in brackets and parentheses, and a
chooser shows one track at a time:

- the artist (the track artist, else the disc artist) and title, which can be
  edited before **New Search**;
- the records found, with artist, title, album and length, and the selected
  record's lyrics below;
- **Accept** (or a double-click) takes the selected lyrics for the track,
  **Never mind** leaves the track as it is, and closing the window stops at the
  current track.

Accepted lyrics replace the track's lyrics without asking, as in EAC. A record
with only timed lyrics is shown without its timestamps; an instrumental record
has none, and accepting no lyrics leaves the track's own. Lyrics are kept with
one newline style and within EAC's 30,000 characters. Searches go through the
shared cache and proxy and honour Work offline.

**Database Options → Lyrics** holds a **Lyrics search server :** field. OAC
searches the LRCLIB server at that address, `https://lrclib.net` by default. In the virtual
workspace, frozen LRCLIB answers cover the virtual albums' titles: lyrics for
"After the Rain" and two versions of "Home Again", no record for "Last Train",
and instrumental records for the rest.

### EAC profile import

EAC's `UseProxy`, `ProxyServer`, `ProxyPort`, `UseProxyAuthentification` and
`DatabaseExportLine` map to these settings. Port 0, which a fresh EAC profile
holds, and an empty export line, which EAC replaces with its default, leave
OAC's values unchanged. An enabled proxy without a usable server is imported as
off, with a note. Loading a profile in EAC does not restore the proxy username
and password, so OAC does not import them either; a note asks for them when
authentication is on. An export line
OAC would reject is reported and left out.

## Responsibilities

| Module | Responsibility |
| --- | --- |
| `metadata/models.py` | Candidate and artwork types; no HTTP or Qt |
| `metadata/providers.py` | Shared source identities, labels and availability |
| `metadata/selection.py` | Reviewable fields, repeated tags and external identities |
| `metadata/artwork.py` | Bounded JPEG/PNG validation with Pillow, independent of Qt |
| `application/metadata.py` | Selected-source lookup and explicit native saves |
| `application/metadata_artwork.py` | Route listings and selected covers by provider |
| `external/musicbrainz/` | Disc identity and validated response-to-native mapping |
| `external/accuraterip/metadata*.py` | AccurateRip metadata and covers, separate from verification |
| `external/ctdb/metadata*.py` | CTDB metadata search, response mapping and cover downloads |
| `external/gnudb/` | CDDB query/read and UTF-8 xmcd records |
| `external/gd3/` | Account-scoped SOAP lookup and selected release retrieval |
| `external/cover_art.py` | Cover Art Archive listings and selected image retrieval |
| `external/http.py`, `resources.py`, `cache.py` | Shared bounded HTTP, cancellation, host pacing and response cache |
| `external/proxy.py`, `preferences/network.py` | The configured proxy server and its session-only password |
| `library/export_lines.py` | Database export line tokens, validation and rendering |
| `ui/settings/database.py`, `provider_options.py` | Database Options pages and each provider's options dialog |
| `ui/proxy_password.py` | The proxy password prompt for worker-thread requests |
| `ui/workflows/metadata.py` | Review, preview and worker lifecycle |
| `ui/workflows/metadata_state.py` | Per-candidate drafts within one lookup |
| `ui/widgets/metadata_results.py` | Sortable release selection and complete track preview |
| `ui/metadata_records.py` | Presentation edits projected onto complete native metadata |
| `core/models/naming.py`, `core/planning/naming.py` | Typed settings and portable name resolution before extraction |

Future providers implement these interfaces and return native records. Service
formats and parsing stay inside adapters. Extraction does not interpret provider
responses or fetch metadata while reading audio.

## Additional providers

All providers share the review, library-save and artwork flow. Their responses
never change the inserted CD's geometry. **Work offline** applies to the selected
online provider; missing cached responses remain unavailable rather than becoming
an absent disc. Native repeated artist, composer and genre values survive review
and output tagging. Unchecked fields retain their existing values.

- **AccurateRip metadata:** JSON POST to `meta.accuraterip.com/discmatch/` using
  the AccurateRip disc identifier. It returns one album, numbered tracks and an
  optional cover. The service currently supports HTTP only. OAC sends no account
  details and uses its own User-Agent. Repeated credits stay separate values;
  OAC does not join or discard them as EAC does.
- **CUETools DB:** metadata-only `lookup2.php` query using the full TOC, including
  data-track markers. Normal, Quick and Thorough select the service's default,
  fast and extensive search modes. Results can come from several source
  databases. Known cover hosts are validated before download; unknown image
  addresses do not invalidate otherwise usable album text.
- **GNUDB:** replaces the retired freedb service in the provider list. The saved
  `freedb` source identifier also accepts EAC imports. HTTPS CDDB protocol 6
  queries precede record reads; reads use the server-returned record key, not a
  calculated disc ID. Configure a contact email in the GNUDB options. Contact
  details are omitted from cache keys. Returned CAA release IDs can supply
  covers. GNUDB requests developer registration before distributing a new client;
  OAC does not send registration email automatically.
- **GD3:** HTTPS SOAP uses the user's web-service account. As EAC's plugin
  stores its account, GD3 Options saves the username and password with the
  settings; the password is plain text in `current.cfg`, like the proxy
  password. Neither enters named profiles, the library or logs. With no saved
  account, a lookup asks for one first. **Sign in…** in the lookup window
  replaces the saved account for the rest of the session, until a different
  account is saved in GD3 Options. When GD3 rejects the saved account, the
  sign-in opens by itself once with the reason, as EAC's plugin asks again
  once; an account entered there is not asked for again after another
  rejection. Search returns summaries; selecting a release retrieves its full
  metadata and inline cover. Only selected editions consume a detail request.
  No automatic retry is made by the transport. Account-scoped cache keys
  exclude the password; echoed authentication headers are stripped before
  caching.

EAC's GD3 plugin sends `ProductCode="EACCDRipper"` and requests
`GetNumberOfLookupsRemaining`, then `MatchCDID` and `RetrieveAlbum`. That
product code selects EAC's subscription route, not a private application secret.
**Database Options → Metadata Provider → GD3 → Show options of the selected
metadata provider → EAC compatibility mode** selects that route explicitly; it
is off by default, because it identifies OAC to GD3 as Exact Audio Copy.
Accounts bought through EAC need it. This mode sends the GD3 plugin's SOAP
client User-Agent format:
`Mozilla/4.0 (compatible; MSIE 6.0; MS Web Services Client Protocol 4.0.30319.42000)`.
The shipped PluginHandler manifest selects CLR 4; this is the documented runtime
version for .NET Framework 4.6 and later. Earlier CLR 4 installations can report
a different suffix. OAC does not load .NET: the value is an HTTP compatibility
header. General mode sends OpenAudioCopy's own User-Agent. Cached responses stay
separate between the two modes. This does not supply a subscription: the user
must sign in with their own account. Account-status, lookup and selected-album
requests were accepted during the authorized EAC-account test. A rejected
general-service request does not prove the password is wrong.

The live GD3 responses contain nullable array entries and can leave the returned
album code at zero. Empty `xsi:nil` entries are ignored; nil entries containing
data are rejected. A zero album code remains bound to the selected request's
album ID, while a different positive returned ID is rejected. Complete numbered
track mapping remains required. These differences have synthetic regression tests.

The shared transport supports bounded GET and POST requests. POST redirects are
refused so credentials cannot be forwarded. Request bodies and headers are
excluded from object representations. Provider response validation and credential
removal happen before cache persistence. HTTP 500 bodies are bounded and available
to the GD3 SOAP fault decoder; faults never become successful cached metadata.

Sources: [EAC release history](https://www.exactaudiocopy.org/whats-new/),
[CTDB plugin](https://cue.tools/wiki/CTDB_EAC_Plugin),
[CTDB server](https://github.com/gchudov/db.cue.tools),
[GNUDB protocol](https://gnudb.org/howtognudb.php),
[GNUDB record format](https://gnudb.org/gnudbformat.php),
[GD3 service guide](https://www.getdigitaldata.com/gd3_web_service_guide.pdf),
[GD3 WSDL](https://gdwebservice.getdigitaldata.com/GD3.asmx?WSDL),
[GD3 EAC subscription](https://www.getdigitaldata.com/AppSignUp/EACSignUpConfirm),
[Microsoft runtime version](https://learn.microsoft.com/en-us/dotnet/api/system.environment.version?view=netframework-4.8.1).

The requests EAC sends to AccurateRip and GD3 informed the authentication and
retrieval sequence. The current public service contracts define these
adapters.

## Retrieval and artwork

MusicBrainz's disc ID uses the audio session's INDEX 01 positions and lead-out;
pregap discovery is unnecessary. Lookup requires one audio session with consecutive
audio track numbers, an exact returned disc ID and a complete medium mapping.
Release timing never replaces source timing. Artist/title search and approximate
TOC matching remain future work.

The disc-ID request includes recordings, artist credits, genres, release groups
and labels. The adapter maps edition details into typed provider-neutral fields,
including paired label names and catalogue numbers; absent details stay empty.
Matching media/discs are already returned by this endpoint. Live API validation
confirmed that the extra `discids` and `releases` includes are rejected here.

Requests use a configured User-Agent and shared pacing of at least 1.1 seconds
between MusicBrainz request starts. Body size, redirects and elapsed time are
bounded. Validated responses use separate namespaces in the existing SQLite
response cache. Invalid responses are not cached as success. Service errors do
not become “no match.”

Artwork requires an explicit listing and selection. The adapter constructs Cover
Art Archive endpoints from validated release/image IDs; response image URLs do
not choose download destinations. HTTPS redirects are limited to Cover Art
Archive and Archive.org hosts. Selected JPEG/PNG images are limited to 16 MiB and
25 million pixels, verified and decoded before preview or embedding. The adapter
requests the archive's 1200-pixel variant and retains its validated bytes.
Downloading does not automatically replace the active cover. Local artwork can
be restored as its complete saved set, including back covers and booklet images.
A selected remote image replaces the front cover.
This also applies to covers included directly in provider metadata, such as GD3's
album image; accepting them preserves existing back covers and booklet images.
Existing native artwork, including imported BMP covers, keeps its bytes, format,
roles and ordering through snapshot creation and review. JPEG/PNG restrictions
apply to newly supplied artwork, not unchanged native records.

## Acceptance and native persistence

Album and track tags are ordered `(name, value)` sequences. Repeated values,
MusicBrainz release/recording identifiers and artwork survive acceptance, SQLite
and FLAC output. Editing a combined display value replaces only that field;
unchanged displays preserve the original separate values. Accepting a different
release replaces its identifier scheme so future cover lookup uses that release.
Sort names follow their associated reviewed names, including soloist credits.
Unchecked names keep their sort values; editing a name clears its old sort value.
The Various Artists flag uses MusicBrainz's designated artist ID, rather
than differences in guest-artist credits.

`Library.save_metadata` replaces accepted metadata, tags and artwork, including
explicit removals, while preserving checksum history. It uses an explicit native
record ID or an unambiguous TOC match; multiple editions are not silently merged.
The legacy importer's additive policy stays separate. Review includes every
native album field and track notes. Presentation state retains fields without a
main-window editor and non-front artwork, avoiding loss on another save.

The SQLite schema keeps ordered `metadata_tags`, with track zero for album
values. No legacy compatibility blobs are introduced; a database in another
format is handled as described in [Persistence](PERSISTENCE.md).

Cancel discards staged changes. Changed sources or edits prevent a stale dialog
from saving. Library saves run transactionally in a worker; shutdown waits
for it and does not apply results to a closing window. Multi-session CUE export
also stops scheduling Save As dialogs during shutdown, preserving committed files.

## Naming

**EAC Options → Filename** configures track, image and CUE basenames plus an
optional album folder. The CUE basename defaults to `%albumtitle%`, with EAC's
filename replacements, as EAC names its sheets; see
[CUE export](AUDIO_OUTPUT.md). Various Artists can select its own track scheme. The
wizard's folder option writes the same separate folder/basename settings. Native
CFG profiles persist them.
EAC imports split supported relative naming paths into native folder and basename
settings. A separate various-artists folder can be enabled, including an empty
folder, independently of the ordinary folder. Unsupported paths are reported
during import instead of installing a template that extraction will reject.

Album tokens: `%albumtitle%`, `%albumartist%`, `%year%`, `%genre%`, `%comment%`,
`%albumcomposer%`, `%albuminterpret%`, `%cdnumber%`, `%totalcds%`, `%numtracks%`,
`%cddbtype%`, `%cddbid%`. Track basenames additionally allow `%title%`, `%artist%`,
`%composer%`, `%tracknr1%`, `%tracknr2%`, `%tracknr3%`, `%lengthmin%`, `%lengthsec%`.
`%%` writes a percent sign, as in EAC. The default scheme is EAC's
`%tracknr2% %title%`, such as "03 Northern Lights"; the setup wizard also offers
"03 - Northern Lights" and other forms. OAC does not offer `%cdcode%`.
Track counts mean all audio tracks in both folders and filenames. Display
numbering never changes source geometry.

As in EAC, a backslash (or slash) in the naming scheme starts a folder:
`%albumartist%\%albumtitle%\%tracknr2% - %title%` writes each track into an
artist and album folder. Those folders come below the album folder template and
are part of the album folder, so the log, CUE sheet and playlist go there too.
Every track of an album shares them, so they can use album tokens only; EAC
would also accept track tokens there, which could spread one album over several
folders.

**OK** in EAC Options checks the names before saving, as EAC does. The scheme
must not be empty or start at a drive or the top folder. It must not contain
`" : * ? < > |`, an unknown token, an unclosed `%` or an unnamed folder. Its
filename needs the track title or a track number. The album folder, image and
CUE names must also make valid names. The options stay open with a message
naming the problem.

**Character Replacements** (EAC Options, after Filename) holds EAC's table for
the nine characters a filename cannot hold: `"`→`''`, `\`→`-`, `/`→`,`,
`:`→`-`, `?` removed, `*`→`x`, `<`→`[`, `>`→`]`, `|`→`!`. It also has three
slots for any other character and its text (`naming/replace/*`). The table
changes album and track information wherever it becomes part of a track,
folder, image, CUE or log name, so "AC/DC" gives "AC,DC". A replacement text
cannot contain one of the nine characters. Anything the table leaves, such as
a control character, becomes `_`.

Names resolve once into the immutable plan, shared by WAV, FLAC and CUE references.
Unicode is normalized and Windows reserved names are handled consistently.
Unknown tokens, traversal, absolute folders and filename collisions fail before
audio reads. The album folder template and the scheme's folders together allow
eight levels; metadata cannot add path levels. Components are bounded to 192
UTF-8 bytes and relative folders to 480 bytes.

Without a folder template the files go straight into the chosen folder, as EAC
writes them. A template creates the resolved album folder beneath it. Existing
files are not overwritten unless **Ask before overwriting files** (EAC Options →
General) is ticked. With it, each existing file is offered before reading with
EAC's question, *File already exists! Overwrite file with new content?*, and
**Yes**, **Yes to all**, **No** and **No to all**:

- Overwriting moves the earlier file to the system trash before reading starts,
  where it can still be recovered. EAC overwrites it directly.
- Keeping a track's file leaves that track out of the extraction.
- Keeping a CUE sheet or playlist, keeping every track, or closing the question
  starts nothing.

Without the option, an extraction that would write an existing file refuses to
start and names the file. The first output preset writes in the album folder
beside the WAV files; an additional preset may have its own folder template
with the same tokens and rules, relative to the chosen folder
([Output folders](AUDIO_OUTPUT.md#output-folders)).

EAC profile import maps `AskOverwrite` to **Ask before overwriting files**,
`DirectoryUse` 1 to **Ask every time** and 0 to **Use this directory**, `ExternalEncoderDeleteSource` 1 to not keeping WAV files, and
the folders of an imported additional encoder's `FileNamingConvention2nd` to
that preset's folder template. A scheme whose folders equal the main scheme's
writes in the album folder. Its filename part and its various-artists and
replace-spaces switches have no separate native setting; a differing value is
reported in the import notes.

## Saved-library lookup

[Library management](LIBRARY.md) uses these same provider services and review
controls for saved discs. Queued requests persist across restarts, use stored
positions without guessing missing geometry, and require explicit field review
before committing. A stale record cannot be overwritten by a queued result.

## Validation

`tests/metadata/` covers published libdiscid vectors, synthetic provider responses,
invalid input, caching, redirects, pacing, cancellation, complete native round
trips, release switching, repeated tags, artwork and real WAV/FLAC/CUE output.
Qt tests cover review, conflicting edits, source changes and shutdown. Physical
drive validation and native Windows execution remain separate work.

Final milestone checks passed 1,352 tests on macOS and Linux Docker, Ruff,
formatting, Pyrefly, Windows-target type checking and the clean installed-wheel
smoke test. Two independent verifiers rechecked the provider and UI revisions;
their confirmed findings were fixed before completion.

A live check using a published libdiscid reference TOC returned a matching release,
replayed it offline, retrieved its Cover Art Archive listing and validated the
selected JPEG. The test used temporary storage and no personal disc data. Personal
contact details are not included in code, fixtures or documentation.

References: [MusicBrainz API](https://musicbrainz.org/doc/MusicBrainz_API),
[request limits and contact](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting),
[Disc ID calculation](https://musicbrainz.org/doc/Disc_ID_Calculation),
[libdiscid vectors](https://github.com/metabrainz/python-discid/blob/master/test_discid.py),
[Various Artists](https://musicbrainz.org/artist/89ad4ac3-39f7-470e-963a-56509c546377),
[Cover Art Archive API](https://musicbrainz.org/doc/Cover_Art_Archive/API),
[Pillow validation](https://pillow.readthedocs.io/en/stable/reference/Image.html).
