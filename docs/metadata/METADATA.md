# Metadata, artwork and output naming

The metadata toolbar groups two native buttons. The provider icon opens
**Get CD Information**, and the chevron beside it selects a provider. The chevron
has its own full-height, 24-pixel-wide hit area and a small original SVG. Both
buttons use the same native drawing as the other transport controls. The icon
changes with the provider selection. The toolbar, settings and setup wizard use
the same saved provider choice.
MusicBrainz, Local library, AccurateRip metadata, CUETools DB, GNUDB and GD3 are
available. Six original SVGs match the application's icon family.

Clicking the toolbar's provider icon opens the dialog and immediately queries the
selected source. The dialog has no provider selector or Search button of its
own, and its title names the source. Local library searches saved records. An
online provider searches that provider even when local records exist. Local
library never makes a metadata network request. Candidates stay staged until
Apply, which updates the loaded CD and its local database record together. The
review keeps existing edits by default. The user can accept changes one at a
time or with **Use all proposed values**. Lookup never changes disc geometry or
verification results.

Matching releases appear in a sortable table with album, artist, date, country,
label/catalogue, format, disc number and edition information when available.
With several results, the user selects one before Apply or artwork lookup is
enabled. A single result opens for review automatically. Sorting keeps the
chosen candidate selected. The dialog shows the candidate's complete track list
and barcode above the field review, including tracks whose metadata already
matches.

Each release/disc candidate keeps a separate dialog-local draft of proposed text,
checked fields, cover listings, previewed artwork and the artwork checkbox.
Switching results or clearing and restoring selection keeps these choices,
including unfinished text. Reopening the dialog starts fresh drafts. Browsing
results never updates the library. Apply validates and saves.

## The library follows the loaded CD

The loaded CD's library entry always holds its current CD information. Every
change is saved to it a moment later, in the background, whichever window or
command made it: the album fields and track list, Edit CD Information,
extended information, lyrics, numbering, the cover, pasted or transformed
titles, Clear Actual CD Information, and applying a lookup. OAC saves a pending
change before another disc is loaded and when OpenAudioCopy closes. A disc
inserted again therefore shows what you last saw, cover included, without a
network request. A CD nobody entered information for gets no entry. The first
piece of information creates the entry, and later changes update that same
entry. When several saved editions share the CD's table of contents and none was
chosen, the first change creates a new edition and leaves the others as they
are. Ripping adds its checksums to the entry. When a save fails, the status bar
reports it and OAC tries again on the next change.

Disc number and total are nullable in presentation state and extraction naming,
as they are in the native library. Their controls display **Unknown** for absent
values. Loading a partial record replaces the entire number/total pair, so a
known disc 2 with unknown total never inherits a false total of 1. When both are
known, the number cannot exceed the total. An unknown value gives an empty
naming token and no output tag, and OAC removes stale inherited number tags.
Compilation status, category and first-track numbering show display defaults
until a source supplies them or the user edits them. Native snapshots keep
untouched defaults as unknown. Deliberately returning a field to its default
still counts as an edit.

**Continue from last track number** starts the loaded disc one number after the
previous disc's final displayed audio track. For example, a six-track disc starting
at 10 leaves 16 as the next disc's starting number. The previous disc need not
have been extracted. Repeated clicks on the same disc keep that starting number.
Checking or sorting tracks does not change it. Editing **First track number**
updates the number remembered for the following disc.

The table, output filename tokens and track tags use the same numbering offset.
Physical track identities, selection, CUE track identities and verification stay
based on the original disc. OAC saves the final number across application
sessions, with separate histories for the normal and virtual workspaces.
Continuation is unavailable without a preceding disc, during workspace work, or
when the next number would exceed the first-track control's 65535 limit. When
reading or writing the history fails, the button is disabled and its tooltip
explains the failure. Manual numbering stays available.

This follows EAC's **Continue from last track number** command and the table
refresh after it. EAC uses a remembered number plus one and derives display
numbers from physical numbers with one offset. EAC's bundled release notes also
document remembering the last CD's final number between sessions. OAC keeps its
existing first-track range and uses the final physical audio track whatever the
table's sort order.

Online MusicBrainz requests require a contact URL or email in the MusicBrainz
options, under **Database Options → Metadata Provider → Show options of the
selected metadata provider**. The application has no built-in contact, and a
permanent project contact is deferred. Local lookup and **Work offline** work
without one. Opening the dialog can reuse fresh saved responses. A failed lookup
offers Retry, which requests an update when online. Offline lookup can use older
saved responses. When offline information is missing or a provider is down, the
message tells the user what to do. HTTP codes and response-cache terms stay out
of the UI.

## Editing the loaded CD's information

**Database → Edit Extended Track Information** (Alt+T) opens EAC's track chooser:
"Please select track", the disc's tracks, **Extended** and **OK**. The track
highlighted in the main window is preselected and **Extended** is the default
button, so Alt+T then Enter edits it at once. Double-clicking a track does the
same. The chooser stays open after each edit, so several tracks can be edited
in turn. Tracks that already have extended information are shown in bold.

**Database → Clear Actual CD Information** (Shift+Del) asks first, as EAC does:
"All data of the actual CD will be deleted!" with a **Base name** field. OK
deletes the album and track information and names each track with the base name
and its number, such as "Track 01". OAC remembers the base name. The command
keeps what OAC read from the disc itself: its layout, gaps, CRCs, UPC, ISRCs and
first track number. It removes cover art and the links to metadata providers,
because they described the cleared release. It also clears the CD's library
entry. **Edit → Undo Clear CD Information** (Ctrl+Z) brings back the information
and the entry while the CD stays loaded. Loading a different disc ends the undo.

## Internet Links

**Help → Internet Links** opens, in the browser, the services and encoders OAC
works with: AccurateRip, the CUETools Database, MusicBrainz, GNUDB, LRCLIB,
LAME, FLAC and Opus, and Exact Audio Copy, whose behaviour OAC follows. EAC's
submenu lists EAC's own pages and encoders.

## Submit CD Information

**Database → Submit CD Information To Metadata Provider** (Alt+U) sends the
CD's information to the provider selected in the toolbar, as in EAC 1.8. It is
enabled only for a provider that takes CD information: GNUDB and MusicBrainz.
EAC 1.8's own providers take none, so EAC's command stays disabled. OAC keeps
EAC's checks, question and wording for the providers that do.

OAC sends the information to **GNUDB** itself. First OAC checks it and reports
any problem with EAC's reasons after "CD information incompatible with GNUDB":

- No music type selected: the category is not one of GNUDB's eleven.
- Incorrect CD artist name: empty, "Unknown", "Unknown Artist", OAC's own text
  for a disc without information, or containing " / ". EAC refuses any "/".
  OAC accepts names such as AC/DC, because only " / " separates the artist from
  the title in a record.
- Incorrect CD title name: empty, "Unknown Title" or OAC's placeholder.
- Problems with disc year: not a year from 1600 on. A full release date sends
  its year.
- Incorrect N. track title name: empty, or a default such as "Track 01".
- No valid CD: a record larger than 64,000 bytes.

Then OAC asks "Are you really sure to submit this CD to the selected metadata
provider, GNUDB?" and says that GNUDB publishes it at once. Work offline must be
off and a contact email set in GNUDB Options, which GNUDB requires as
`User-Email`. A window shows the status and GNUDB's answer, and lets the user
cancel.

OAC asks GNUDB for its current record of the disc in the chosen category. That
is the record the information was taken from, or otherwise a record with the
disc ID. GNUDB asks clients to submit only changed information, so OAC refuses a
record equal to GNUDB's. OAC sends a changed record as the next revision and a
new record as revision 0. The record is xmcd in UTF-8 with the track offsets,
disc length, revision, `# Submitted via: OpenAudioCopy <version>` and every
keyword in GNUDB's order. A data track's title is "Data". Values longer than one
line continue on lines of at most 256 characters. OAC posts the record to
`https://gnudb.gnudb.org/~cddb/submit.cgi` with `Submit-Mode: submit`. GNUDB has
no test mode. OAC shows GNUDB's immediate answer. GNUDB checks the record later
and emails a rejection to the contact address. Submissions bypass the response
cache.

**MusicBrainz** takes disc IDs only on its website. After asking, OAC opens
`https://musicbrainz.org/cdtoc/attach` with the disc ID, track count and TOC.
There the user signs in, chooses the release and submits the edit. If no
browser opens, OAC shows the link for the user to copy.

GNUDB asks that a new client be registered before it is distributed, and that
its hello string carry the developer's contact address. OAC sends neither a
registration nor a developer address yet. See [GNUDB](#additional-providers).

## Database Options

**OAC → Database Options…** (F12) follows EAC 1.8's **freedb / Database
Options** sheet, with the pages **Metadata Provider**, **Proxy** and **Export**.
EAC captions the proxy page " AccurateRip meta ", which is a leftover. OAC calls
it **Proxy**. As on the other option sheets, edits on all three pages are
staged. OK saves them together, and Cancel discards them.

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
sheet. The sheet's OK saves them, and its Cancel discards them. The main window's
provider menu, beside the lookup button, ends with a separator and **Show options
of the selected metadata provider…**, which opens the same dialog for the
selected provider. With no sheet open, that dialog's OK saves at once. The
configuration wizard uses the same provider page.

### Proxy

The page has EAC's six controls, without EAC's stray spaces:

- **Use Proxy Server for HTTP access**;
- **Proxy Server:** and **Port:**, with a port from 1 to 65535;
- **Use authentication for Proxy Server**, which EAC spells
  "authentification";
- **Proxy username:** and **Proxy password:**.

Server, port and the authentication checkbox are enabled only with the proxy
on. Username and password are enabled only when authentication is on too.
OK refuses an enabled proxy without a server, a port typed into the server field,
or authentication without a username, as EAC's page refuses missing proxy
information and a missing username.

Every web request OAC makes uses the one shared `HttpxTransport`, which reads
the saved proxy for each request: metadata lookups for every online provider,
their cover art and Cover Art Archive images, AccurateRip disc and drive-offset
databases, CTDB verification and repair data, and GD3. OAC makes no update
checks or other web requests. The virtual workspace keeps its closed demo
transport and never uses the proxy.

OAC supports HTTP proxies. The connection to the proxy is plain HTTP. OAC
forwards HTTP requests through the proxy and tunnels HTTPS requests with CONNECT,
so TLS still runs end to end to the service. Authentication is HTTP Basic. As
EAC does, OAC sends it with every request and does not wait for a challenge. OAC
does not support TLS connections to the proxy itself, SOCKS, Digest, NTLM or
Negotiate. With the proxy off, httpx's standard `HTTP_PROXY`, `HTTPS_PROXY`,
`ALL_PROXY` and `NO_PROXY` environment variables still apply, as before.

**OAC saves the proxy password as plain text** in `current.cfg`. Named
profiles leave out the proxy and GD3 usernames and passwords, and loading one
keeps the account details already saved. This is a deliberate interim choice.
To keep the password out of the file, leave it empty. With authentication on and
no saved password, the first web request of a session opens **Proxy
Authentication**, modelled on EAC's prompt: "Please enter your proxy password",
a **Proxy password:** field, OK and Cancel. The entered password lasts until OAC
exits and is never saved. Requests made while the prompt is open share its
answer. Cancel fails the request before anything is sent, with a message that
says so. The next request asks again. EAC's prompt has no Cancel and carries on
with an empty password. When the proxy refuses the credentials with HTTP 407,
the request fails with that reason. OAC forgets an entered password, so the next
request asks again.

### Export

**Construction of database export lines** holds a template with EAC's tokens.
The default is EAC's startup default, `%tracknr%;%artist%;%title%;%tracklen%`,
which EAC keeps in its `DatabaseExportLine` setting. Below it, the page lists
the tokens in EAC's order and wording:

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

Tokens ignore case, and `%%` writes a percent sign. EAC accepts both, though
its list omits `%%`. OAC does not support `%cdcode%`. Like EAC's page, OK rejects
an empty line, a line without any token, an unknown token or a stray `%`. The
line is limited to EAC's 250 characters.

For the loaded disc, OAC calculates `%cddbid%` from the full TOC, including any
data track. For a saved disc, it is the CDDB ID imported with an EAC record, and
otherwise empty. A saved record keeps only audio tracks, so a calculated ID would
be wrong for a disc with a data track. `%trackcrc%` is the library's copy CRC for
the track, from an OAC copy or an imported EAC Copy CRC, when exactly one value
is saved. Different saved values, or none, leave it empty. The loaded disc uses
the saved record it came from, or otherwise the one saved record with the same
TOC.

**Database → Export CD Information To** offers EAC's **Clipboard**, **Text
File…**, **DB Text File…**, **CDPLAYER.INI** and **.CDT File**, plus OAC's
**CSV File…**. **Export Whole Database To → CDPLAYER.INI** and **DB Text
File…** follow them, as in EAC's menu. Text File writes OAC's readable disc
information. EAC's Text File is also a fixed readable layout and does not use the
template. DB Text File writes one templated line per track of the loaded disc.
Export Whole Database writes every saved disc, ordered by artist and title as
EAC reads its database. As EAC writes it, a DB Text File is UTF-16
little-endian with a byte-order mark and CRLF line endings, with no quoting or
escaping. OAC replaces a line break inside a value with a space, so that each
track keeps one line. EAC writes the line break unchanged. OAC does not truncate
long values at EAC's length limits.

### CDPLAYER.INI

Windows CD Player kept the titles of the CDs it had seen in CDPLAYER.INI, one
section per disc. EAC reads and writes that file in the Windows folder and does
not ask for a file. OAC does the same on Windows. On other systems the file is
`cdplayer.ini` in OAC's settings folder (Help → App Data → Settings). The
virtual workspace keeps its own file beside its library.

- **Database → Get CD Information From → CDPLAYER.INI** takes the disc's
  artist, title and track titles from its entry. The file has no track
  artists, so every listed track takes the disc artist, as EAC's filled record
  does. Without an entry, OAC says so and changes nothing.
- **Export CD Information To → CDPLAYER.INI** (Alt+I) and **Export Whole
  Database To → CDPLAYER.INI** write EAC's keys: `artist=`, `title=`,
  `numtracks=` (at most 99) and `0=`, `1=`, … for the track titles in TOC
  order. As Windows' own INI functions do, OAC updates an existing section
  key by key. Other keys, such as `order=` and `numplay=`, and stale track keys
  stay. OAC keeps other sections and lines.

As EAC writes it, a section's name is the disc's Windows media identity in
hexadecimal, without leading zeros. The identity sums every track's start
address from the full TOC, packed as minute, second and frame bytes with the
two-second lead-in. A disc of one or two tracks also adds its first track's
frame and its length in frames. That rule comes from Wine's reimplementation of
the Windows CD audio driver. It has not been compared with a file written by EAC
or by Windows. When a saved disc was imported from an EAC database, it uses the
value EAC stored. Otherwise the value comes from the disc's saved tracks, which
keep no data track.

The file keeps its encoding: UTF-16 with a byte-order mark, UTF-8, or ANSI
(Windows-1252). A new file is UTF-16, which the Windows profile functions read,
so no title is lost. OAC converts an ANSI file to UTF-16 only when a title needs
it. A line break inside a value becomes a space.

### Lyrics

**Database → Get Lyrics From Metadata Provider** (Alt+Y) searches
[LRCLIB](https://lrclib.net), an open lyrics database with a public API, for
every track in turn. EAC 1.8 searched the web for pages of lyrics sites and
read those pages. OAC does not scrape sites. As in EAC, a search leaves out
parts in brackets and parentheses, and a chooser shows one track at a time:

- the artist and title, which the user can edit before **New Search**. The
  artist is the track artist, or else the disc artist.
- the records found, with artist, title, album and length, and the selected
  record's lyrics below.
- **Accept**, or a double-click, takes the selected lyrics for the track.
  **Never mind** leaves the track as it is. Closing the window stops at the
  current track.

Accepted lyrics replace the track's lyrics without asking, as in EAC. The
chooser shows a record with only timed lyrics without its timestamps. An
instrumental record has no lyrics, and accepting no lyrics leaves the track's
own. OAC stores lyrics with one newline style and within EAC's 30,000
characters. Searches go through the shared cache and proxy and honour Work
offline.

**Database Options → Lyrics** holds a **Lyrics search server :** field. OAC
searches the LRCLIB server at that address, `https://lrclib.net` by default. In
the virtual workspace, frozen LRCLIB answers cover the virtual albums' titles:
lyrics for "After the Rain" and two versions of "Home Again", no record for
"Last Train", and instrumental records for the rest.

### EAC profile import

EAC's `UseProxy`, `ProxyServer`, `ProxyPort`, `UseProxyAuthentification` and
`DatabaseExportLine` map to these settings. Port 0, which a fresh EAC profile
holds, and an empty export line, which EAC replaces with its default, leave
OAC's values unchanged. OAC imports an enabled proxy without a usable server as
off, with a note. Loading a profile in EAC does not restore the proxy username
and password, so OAC does not import them either. A note asks for them when
authentication is on. OAC reports an export line it would reject and leaves it
out.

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
online provider. A missing cached response counts as unavailable and never as an
absent disc. Native repeated artist, composer and genre values survive review
and output tagging. Unchecked fields keep their existing values.

- **AccurateRip metadata.** OAC sends a JSON POST to
  `meta.accuraterip.com/discmatch/` with the AccurateRip disc identifier. The
  service returns one album, numbered tracks and an optional cover. It currently
  supports HTTP only. OAC sends no account details and uses its own User-Agent.
  Repeated credits stay separate values. EAC joins or discards them, and OAC
  does not.
- **CUETools DB.** OAC sends a metadata-only `lookup2.php` query with the full
  TOC, including data-track markers. Normal, Quick and Thorough select the
  service's default, fast and extensive search modes. Results can come from
  several source databases. OAC validates known cover hosts before download. An
  unknown image address does not invalidate otherwise usable album text.
- **GNUDB.** GNUDB replaces the retired freedb service in the provider list. The
  saved `freedb` source identifier also accepts EAC imports. OAC sends an HTTPS
  CDDB protocol 6 query before reading a record. The read uses the record key
  the server returned, not a calculated disc ID. Configure a contact email in
  the GNUDB options. Cache keys leave out contact details. Returned CAA release
  IDs can supply covers. GNUDB requests developer registration before a new
  client is distributed. OAC does not send registration email automatically.
- **GD3.** OAC uses HTTPS SOAP with the user's web-service account. As EAC's
  plugin stores its account, GD3 Options saves the username and password with
  the settings. The password is plain text in `current.cfg`, like the proxy
  password. Neither enters named profiles, the library or logs. With no saved
  account, a lookup asks for one first. **Sign in…** in the lookup window
  replaces the saved account for the rest of the session, until a different
  account is saved in GD3 Options. When GD3 rejects the saved account, the
  sign-in opens once by itself and shows the reason, as EAC's plugin asks again
  once. If GD3 then rejects an account entered there, OAC does not ask again.
  Search returns summaries. Selecting a release retrieves its full metadata and
  inline cover. Only a selected edition uses a detail request. The transport
  makes no automatic retry. Account-scoped cache keys exclude the password, and
  OAC strips echoed authentication headers before caching.

EAC's GD3 plugin sends `ProductCode="EACCDRipper"` and requests
`GetNumberOfLookupsRemaining`, then `MatchCDID` and `RetrieveAlbum`. That
product code selects EAC's subscription route. It is not a private application
secret. **Database Options → Metadata Provider → GD3 → Show options of the
selected metadata provider → EAC compatibility mode** selects that route
explicitly. The mode is off by default, because it identifies OAC to GD3 as
Exact Audio Copy. Accounts bought through EAC need it. This mode sends the GD3
plugin's SOAP client User-Agent format:
`Mozilla/4.0 (compatible; MSIE 6.0; MS Web Services Client Protocol 4.0.30319.42000)`.
The PluginHandler manifest that ships with EAC selects CLR 4, and
4.0.30319.42000 is the documented runtime version for .NET Framework 4.6 and
later. Earlier CLR 4 installations can report a different suffix. OAC does not
load .NET. The value is only an HTTP compatibility header. General mode sends
OpenAudioCopy's own User-Agent. Cached responses stay separate between the two
modes. The mode supplies no subscription, and the user must sign in with their
own account. GD3 accepted account-status, lookup and selected-album requests
during the authorized EAC-account test. A rejected general-service request does
not prove the password is wrong.

The live GD3 responses contain nullable array entries and can leave the returned
album code at zero. The adapter ignores empty `xsi:nil` entries and rejects nil
entries that contain data. A zero album code stays bound to the selected
request's album ID. The adapter rejects a different positive returned ID. It
still requires a complete numbered track mapping. These differences have
synthetic regression tests.

The shared transport supports bounded GET and POST requests. It refuses POST
redirects so that it cannot forward credentials. Object representations leave
out request bodies and headers. Provider response validation and credential
removal happen before the response is cached. HTTP 500 bodies are bounded and
available to the GD3 SOAP fault decoder. A fault never becomes successful cached
metadata.

Sources: [EAC release history](https://www.exactaudiocopy.org/whats-new/),
[CTDB plugin](https://cue.tools/wiki/CTDB_EAC_Plugin),
[CTDB server](https://github.com/gchudov/db.cue.tools),
[GNUDB protocol](https://gnudb.org/howtognudb.php),
[GNUDB record format](https://gnudb.org/gnudbformat.php),
[GD3 service guide](https://www.getdigitaldata.com/gd3_web_service_guide.pdf),
[GD3 WSDL](https://gdwebservice.getdigitaldata.com/GD3.asmx?WSDL),
[GD3 EAC subscription](https://www.getdigitaldata.com/AppSignUp/EACSignUpConfirm),
[Microsoft runtime version](https://learn.microsoft.com/en-us/dotnet/api/system.environment.version?view=netframework-4.8.1).

OAC's authentication and retrieval sequence is based on the requests EAC sends
to AccurateRip and GD3. The adapters follow the current public service
contracts.

## Retrieval and artwork

MusicBrainz's disc ID uses the audio session's INDEX 01 positions and lead-out,
so lookup needs no pregap discovery. Lookup requires one audio session with
consecutive audio track numbers, an exact returned disc ID and a complete medium
mapping. Release timing never replaces source timing. Artist/title search and
approximate TOC matching are future work.

The disc-ID request includes recordings, artist credits, genres, release groups
and labels. The adapter maps edition details into typed provider-neutral fields,
including paired label names and catalogue numbers. Absent details stay empty.
This endpoint already returns the matching media/discs. Live API validation
confirmed that this endpoint rejects the extra `discids` and `releases`
includes.

Requests use a configured User-Agent and shared pacing of at least 1.1 seconds
between MusicBrainz request starts. The transport bounds body size, redirects
and elapsed time. Validated responses use separate namespaces in the existing
SQLite response cache. Invalid responses are never cached as success. A service
error never counts as no match.

Artwork requires an explicit listing and selection. The adapter builds Cover Art
Archive endpoints from validated release/image IDs. Image URLs in responses never
choose download destinations. The adapter follows HTTPS redirects only to Cover
Art Archive and Archive.org hosts. A selected JPEG/PNG image is limited to 16 MiB
and 25 million pixels, and OAC verifies and decodes it before preview or
embedding. The adapter requests the archive's 1200-pixel variant and keeps its
validated bytes. Downloading does not automatically replace the active cover.
Local artwork can be restored as its complete saved set, including back covers
and booklet images. A selected remote image replaces the front cover. The same
applies to covers included directly in provider metadata, such as GD3's album
image. Accepting them keeps existing back covers and booklet images. Existing
native artwork, including imported BMP covers, keeps its bytes, format, roles and
ordering through snapshot creation and review. The JPEG/PNG restrictions apply
only to newly supplied artwork and leave unchanged native records alone.

## Acceptance and native persistence

Album and track tags are ordered `(name, value)` sequences. Repeated values,
MusicBrainz release/recording identifiers and artwork survive acceptance, SQLite
and FLAC output. Editing a combined display value replaces only that field.
Unchanged displays keep the original separate values. Accepting a different
release replaces its identifier scheme so future cover lookup uses that release.
Sort names follow their associated reviewed names, including soloist credits.
Unchecked names keep their sort values. Editing a name clears its old sort
value. The Various Artists flag comes from MusicBrainz's designated artist ID.
Differences in guest-artist credits do not set it.

`Library.save_metadata` replaces accepted metadata, tags and artwork, including
explicit removals, and keeps checksum history. It uses an explicit native record
ID or an unambiguous TOC match. It never merges several editions silently. The
legacy importer's additive policy stays separate. Review includes every native
album field and track notes. Presentation state keeps fields that have no
main-window editor, and non-front artwork, so another save does not lose them.

The SQLite schema keeps ordered `metadata_tags`, with track zero for album
values. The schema adds no legacy compatibility blobs.
[Persistence](../architecture/PERSISTENCE.md) describes how OAC handles a
database in another format.

Cancel discards staged changes. Changed sources or edits prevent a stale dialog
from saving. Library saves run as transactions in a worker. Shutdown waits for
the worker and does not apply results to a closing window. During shutdown,
multi-session CUE export also stops scheduling Save As dialogs, and files it
already committed stay in place.

## Naming

**EAC Options → Filename** configures track, image and CUE basenames plus an
optional album folder. As EAC names its sheets, the CUE basename defaults to
`%albumtitle%` with EAC's filename replacements. See
[CUE export](../output/AUDIO_OUTPUT.md). Various Artists discs can use their own
track scheme. The wizard's folder option writes the same separate
folder/basename settings. Native CFG profiles store them. An EAC import splits
supported relative naming paths into native folder and basename settings. A
separate various-artists folder can be enabled, including an empty folder,
independently of the ordinary folder. The import reports unsupported paths and
does not install a template that extraction would reject.

Album tokens: `%albumtitle%`, `%albumartist%`, `%year%`, `%genre%`, `%comment%`,
`%albumcomposer%`, `%albuminterpret%`, `%cdnumber%`, `%totalcds%`, `%numtracks%`,
`%cddbtype%`, `%cddbid%`. Track basenames also allow `%title%`, `%artist%`,
`%composer%`, `%tracknr1%`, `%tracknr2%`, `%tracknr3%`, `%lengthmin%`, `%lengthsec%`.
`%%` writes a percent sign, as in EAC. The default scheme is EAC's
`%tracknr2% %title%`, such as "03 Northern Lights". The setup wizard also offers
"03 - Northern Lights" and other forms. OAC does not offer `%cdcode%`.
Track counts mean all audio tracks in both folders and filenames. Display
numbering never changes source geometry.

As in EAC, a backslash or slash in the naming scheme starts a folder. For
example, `%albumartist%\%albumtitle%\%tracknr2% - %title%` writes each track into
an artist and album folder. Those folders come below the album folder template
and are part of the album folder, so the log, CUE sheet and playlist go there
too. Every track of an album shares them, so they can use album tokens only. EAC
would also accept track tokens there, which could spread one album over several
folders.

**OK** in EAC Options checks the names before saving, as EAC does. The scheme
must not be empty or start at a drive or the top folder. It must not contain
`" : * ? < > |`, an unknown token, an unclosed `%` or an unnamed folder. Its
filename needs the track title or a track number. The album folder, image and
CUE names must also make valid names. The options stay open with a message
naming the problem.

**Character Replacements**, the EAC Options page after Filename, holds EAC's
table for the nine characters a filename cannot hold: `"`→`''`, `\`→`-`, `/`→`,`,
`:`→`-`, `?` removed, `*`→`x`, `<`→`[`, `>`→`]`, `|`→`!`. It also has three
slots for any other character and its text, saved as `naming/replace/*`. The table
changes album and track information wherever it becomes part of a track,
folder, image, CUE or log name, so "AC/DC" gives "AC,DC". A replacement text
cannot contain one of the nine characters. Anything the table leaves, such as
a control character, becomes `_`.

OAC resolves names once into the immutable plan, which WAV, FLAC and CUE
references share. It normalizes Unicode and handles Windows reserved names
consistently. Unknown tokens, traversal, absolute folders and filename
collisions fail before audio reads. The album folder template and the scheme's
folders together allow eight levels. Metadata cannot add path levels. Each path
component is at most 192 UTF-8 bytes, and each relative folder at most 480
bytes.

Without a folder template the files go straight into the chosen folder, as EAC
writes them. A template creates the resolved album folder beneath it. OAC
overwrites existing files only when **Ask before overwriting files** in EAC
Options → General is ticked. With it ticked, OAC asks about each existing file
before reading, with EAC's question, *File already exists! Overwrite file with
new content?*, and **Yes**, **Yes to all**, **No** and **No to all**:

- Overwriting moves the earlier file to the system trash before reading starts,
  where it can still be recovered. EAC overwrites it directly.
- Keeping a track's file leaves that track out of the extraction.
- Keeping a CUE sheet or playlist, keeping every track, or closing the question
  starts nothing.

Without the option, an extraction that would write an existing file refuses to
start and names the file. The first output preset writes in the album folder
beside the WAV files. An additional preset may have its own folder template with
the same tokens and rules, relative to the chosen folder. See
[Output folders](../output/AUDIO_OUTPUT.md#output-folders).

EAC profile import maps these settings:

- `AskOverwrite` to **Ask before overwriting files**;
- `DirectoryUse` 1 to **Ask every time** and 0 to **Use this directory**;
- `ExternalEncoderDeleteSource` 1 to not keeping WAV files;
- the folders of an imported additional encoder's `FileNamingConvention2nd` to
  that preset's folder template.

A scheme whose folders equal the main scheme's writes in the album folder. Its
filename part and its various-artists and replace-spaces switches have no
separate native setting. The import notes report a differing value.

## Saved-library lookup

[Library management](LIBRARY.md) uses these same provider services and review
controls for saved discs. Queued requests persist across restarts and use
stored positions. They never guess missing geometry, and they require explicit
field review before committing. A queued result cannot overwrite a stale
record.

## Validation

`tests/metadata/` covers published libdiscid vectors, synthetic provider responses,
invalid input, caching, redirects, pacing, cancellation, complete native round
trips, release switching, repeated tags, artwork and real WAV/FLAC/CUE output.
Qt tests cover review, conflicting edits, source changes and shutdown. Physical
drive validation and native Windows execution are separate work.

Final milestone checks passed 1,352 tests on macOS and Linux Docker, Ruff,
formatting, Pyrefly, Windows-target type checking and the clean installed-wheel
smoke test. Two independent verifiers rechecked the provider and UI revisions.
Their confirmed findings were fixed before completion.

A live check using a published libdiscid reference TOC returned a matching release,
replayed it offline, retrieved its Cover Art Archive listing and validated the
selected JPEG. The test used temporary storage and no personal disc data. Code,
fixtures and documentation contain no personal contact details.

References: [MusicBrainz API](https://musicbrainz.org/doc/MusicBrainz_API),
[request limits and contact](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting),
[Disc ID calculation](https://musicbrainz.org/doc/Disc_ID_Calculation),
[libdiscid vectors](https://github.com/metabrainz/python-discid/blob/master/test_discid.py),
[Various Artists](https://musicbrainz.org/artist/89ad4ac3-39f7-470e-963a-56509c546377),
[Cover Art Archive API](https://musicbrainz.org/doc/Cover_Art_Archive/API),
[Pillow validation](https://pillow.readthedocs.io/en/stable/reference/Image.html).
