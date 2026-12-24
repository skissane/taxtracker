"""Extract plain text from .eml files inside a ZIP archive into a new ZIP archive."""

import click

from lifetracker.cli.eml_zip import EmlHeaders, iter_eml_zip


def convert_eml_zip_to_txt(input_zip_path: str, output_zip_path: str) -> int:
    """Extract the plain-text body of every .eml member of *input_zip_path*
    into a .txt file in *output_zip_path*.

    Returns the number of .txt files written.
    """
    extracted = 0
    for out_zip, filename, msg in iter_eml_zip(input_zip_path, output_zip_path, "Starting extraction..."):
        # Extract the text/plain body.
        # Safely traverses multipart/alternative and multipart/related structures
        plain_text_part = msg.get_body(preferencelist=("plain",))

        # Skip the email if no text/plain body exists
        if not plain_text_part:
            click.echo(f"Skipped: {filename} (No text/plain body found)")
            continue

        body = plain_text_part.get_content()

        headers = EmlHeaders.of(msg)

        # Build the clean text structure combining headers and body
        text_content = (
            f"Subject: {headers.subject}\nFrom: {headers.sender}\n"
            f"To: {headers.recipient}\nDate: {headers.date}\n{'-' * 40}\n\n{body}"
        )

        # Write the generated text directly into the output ZIP.
        # Strip the .eml extension and add .txt
        txt_filename = filename[:-4] + ".txt"

        # encode the string to bytes before writing to the zip
        out_zip.writestr(txt_filename, text_content.encode("utf-8"))
        extracted += 1

        click.echo(f"Success: {txt_filename}")

    return extracted


@click.command("zip-eml-to-txt")
@click.argument("input_zip")
@click.argument("output_zip")
def zip_eml_to_txt_command(input_zip: str, output_zip: str) -> None:
    """Extract plain text from EML files in ZIP to TXT files in new ZIP"""
    click.echo(f"Reading from: {input_zip}")
    click.echo(f"Writing to: {output_zip}")

    convert_eml_zip_to_txt(input_zip, output_zip)
    click.echo(f"\nBatch complete! Your extracted files are saved in {output_zip!r}")
