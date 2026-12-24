"""Shared loop for the commands that convert each .eml file in a ZIP archive into a file in a new ZIP archive."""

import email
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage

import click


@dataclass(frozen=True)
class EmlHeaders:
    """The headers the converted files show, with a placeholder for each one that's missing."""

    subject: str
    sender: str
    recipient: str
    date: str

    @classmethod
    def of(cls, msg: EmailMessage) -> EmlHeaders:
        return cls(
            subject=msg.get("Subject", "No Subject"),
            sender=msg.get("From", "Unknown Sender"),
            recipient=msg.get("To", "Unknown Recipient"),
            date=msg.get("Date", "Unknown Date"),
        )


def iter_eml_zip(
    input_zip_path: str, output_zip_path: str, start: str
) -> Iterator[tuple[zipfile.ZipFile, str, EmailMessage]]:
    """Yield ``(out_zip, filename, message)`` for each .eml member of *input_zip_path*, with *out_zip* open on
    *output_zip_path* for the caller to write each converted file to.

    Raises ``ClickException`` if the input has no .eml files, before the output is opened, so that it leaves no
    output. Echoes *start* (e.g. "Starting conversion...") before the first message.
    """
    with zipfile.ZipFile(input_zip_path, "r") as in_zip:
        eml_files = [f for f in in_zip.namelist() if f.lower().endswith(".eml")]
        if not eml_files:
            raise click.ClickException("No .eml files found in the input ZIP.")

        with zipfile.ZipFile(output_zip_path, "w", zipfile.ZIP_DEFLATED) as out_zip:
            click.echo(start)
            for filename in eml_files:
                # Read the .eml file directly from the ZIP into memory
                with in_zip.open(filename, "r") as f:
                    msg = email.message_from_binary_file(f, policy=policy.default)
                yield out_zip, filename, msg
