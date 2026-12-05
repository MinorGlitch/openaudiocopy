"""The CD Layout Editor's menus, by command name."""

# EAC's menus: its wording, order and separators. OAC adds Save Project, Move
# Track Up/Down and Full Erase. Keys come from the shortcut catalog.
LAYOUT_MENUS: tuple[tuple[str, tuple[tuple[str, str] | None, ...]], ...] = (
    (
        "&File",
        (
            ("new", "&New CUE Sheet"),
            None,
            ("open", "&Load CUE Sheet / Project..."),
            ("save_cue", "&Save CUE Sheet..."),
            ("save_project", "Save &Project..."),
            None,
            ("edit_cue", "&Edit CUE Sheet..."),
            None,
            ("close", "E&xit"),
        ),
    ),
    (
        "&Layout",
        (
            ("append", "Append Files As New Track (Index &1)..."),
            ("append_pregaps", "Append Files As New Track (Index &0 && 1)..."),
            ("append_indices", "Append Files As New &Index..."),
            None,
            ("edit", "&Edit Selected Indices..."),
            # OAC's: a track's titles, silence and indices in one place.
            ("track_properties", "Track &Properties..."),
            ("remove", "Delete Selected I&ndices"),
            ("up", "Move Track &Up"),
            ("down", "Move Track &Down"),
            None,
            ("information", "Edit &CD Information..."),
            None,
            ("append_gap", "&Add 2 Second Gap On Append"),
        ),
    ),
    (
        "&CD-R",
        (
            ("write", "&Write CD..."),
            None,
            ("media", "&Display CD-R Information..."),
            ("capacity", "&Test CD-R Capacity..."),
            ("import_disc_types", "&Import EAC CD-R Types..."),
            None,
            ("quick_erase", "&Quick Erase CD-RW..."),
            ("erase", "&Full Erase CD-RW..."),
        ),
    ),
)
