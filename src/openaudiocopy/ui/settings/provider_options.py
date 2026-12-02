"""Each metadata provider's own options, in a small dialog as EAC's plugins have.

The dialog edits a copy of the values. Database Options stages them until its
OK; the main window's provider menu saves them on the dialog's OK.
"""

from collections.abc import Mapping

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QWidget,
)

from openaudiocopy.metadata.providers import provider_info
from openaudiocopy.preferences.fields import SettingValue

# The saved settings each provider's dialog edits. Providers without an entry
# have nothing to configure.
PROVIDER_OPTIONS: Mapping[str, tuple[str, ...]] = {
    "musicbrainz": ("metadata/musicbrainz/contact",),
    "ctdb": ("metadata/ctdb/search",),
    "freedb": ("metadata/gnudb/email",),
    "gd3": (
        "metadata/gd3/username",
        "metadata/gd3/password",
        "metadata/gd3/eac_subscription",
    ),
}

CTDB_SEARCHES = (
    ("Normal", "default"),
    ("Quick", "fast"),
    ("Thorough", "extensive"),
)


def has_options(provider: str) -> bool:
    return provider in PROVIDER_OPTIONS


def _help(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class ProviderOptionsDialog(QDialog):
    def __init__(
        self,
        provider: str,
        values: Mapping[str, SettingValue],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        if not has_options(provider):
            raise ValueError("This metadata provider has no options")

        self.provider = provider
        self.contact: QLineEdit | None = None
        self.gnudb_email: QLineEdit | None = None
        self.ctdb_search: QComboBox | None = None
        self.gd3_username: QLineEdit | None = None
        self.gd3_password: QLineEdit | None = None
        self.eac_subscription: QCheckBox | None = None

        self.setWindowTitle(f"{provider_info(provider).name} Options")
        self.setMinimumWidth(420)

        # Each row is a labelled field, or a widget spanning the dialog.
        rows: list[tuple[str, QWidget] | QWidget] = []

        if provider == "musicbrainz":
            self.contact = QLineEdit(str(values["metadata/musicbrainz/contact"]))
            self.contact.setObjectName("contact")
            rows.append(("Contact email or website:", self.contact))
            rows.append(
                _help("MusicBrainz requires contact information for online searches.")
            )
        elif provider == "freedb":
            self.gnudb_email = QLineEdit(str(values["metadata/gnudb/email"]))
            self.gnudb_email.setObjectName("gnudb_email")
            rows.append(("Contact email:", self.gnudb_email))
            rows.append(_help("GNUDB requires a contact email for online searches."))
        elif provider == "ctdb":
            self.ctdb_search = QComboBox()
            self.ctdb_search.setObjectName("ctdb_search")
            for name, value in CTDB_SEARCHES:
                self.ctdb_search.addItem(name, value)
            self.ctdb_search.setCurrentIndex(
                self.ctdb_search.findData(values["metadata/ctdb/search"])
            )
            rows.append(("Search:", self.ctdb_search))
        else:
            self.gd3_username = QLineEdit(str(values["metadata/gd3/username"]))
            self.gd3_username.setObjectName("gd3_username")
            self.gd3_password = QLineEdit(str(values["metadata/gd3/password"]))
            self.gd3_password.setObjectName("gd3_password")
            self.gd3_password.setEchoMode(QLineEdit.EchoMode.Password)

            self.eac_subscription = QCheckBox("EAC compatibility mode")
            self.eac_subscription.setObjectName("eac_subscription")
            self.eac_subscription.setChecked(
                bool(values["metadata/gd3/eac_subscription"])
            )

            rows.append(("Username:", self.gd3_username))
            rows.append(("Password:", self.gd3_password))
            rows.append(
                _help(
                    "Saved with your settings. Leave them empty to sign in when "
                    "searching. Lookups may use account credits."
                )
            )
            rows.append(self.eac_subscription)
            rows.append(
                _help(
                    "Identify as Exact Audio Copy. Needed for GD3 accounts bought "
                    "through EAC."
                )
            )

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout(self)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for row in rows:
            if isinstance(row, tuple):
                form.addRow(*row)
            else:
                form.addRow(row)
        form.addRow(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def values(self) -> dict[str, SettingValue]:
        """The edited settings; only this provider's keys."""
        if self.contact is not None:
            return {"metadata/musicbrainz/contact": self.contact.text()}

        if self.gnudb_email is not None:
            return {"metadata/gnudb/email": self.gnudb_email.text()}

        if self.ctdb_search is not None:
            return {"metadata/ctdb/search": str(self.ctdb_search.currentData())}

        assert self.gd3_username is not None
        assert self.gd3_password is not None
        assert self.eac_subscription is not None
        return {
            "metadata/gd3/username": self.gd3_username.text().strip(),
            "metadata/gd3/password": self.gd3_password.text(),
            "metadata/gd3/eac_subscription": self.eac_subscription.isChecked(),
        }
