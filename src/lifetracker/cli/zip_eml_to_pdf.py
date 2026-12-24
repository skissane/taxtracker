"""Convert .eml files inside a ZIP archive into PDFs within a new ZIP archive."""

from html import escape
from pathlib import Path
from string import Template

import click
import pdfkit

from lifetracker.cli.eml_zip import EmlHeaders, iter_eml_zip

TEMPLATE_PATH = Path(__file__).parent / "zip_eml_to_pdf.template.html"


def convert_eml_zip_to_pdf(input_zip_path: str, output_zip_path: str) -> int:
    """Convert every .eml member of *input_zip_path* into a PDF in *output_zip_path*.

    Returns the number of PDFs written.
    """
    # Options to suppress command line output from wkhtmltopdf
    options = {"quiet": ""}
    html_template = TEMPLATE_PATH.read_text()

    converted = 0
    for out_zip, filename, msg in iter_eml_zip(input_zip_path, output_zip_path, "Starting conversion..."):
        headers = EmlHeaders.of(msg)

        # Extract the email body while preferring body parts over attachments.
        body_part = msg.get_body(preferencelist=("html", "plain"))
        if body_part is None:
            # No text body, e.g. a message that is only an attachment.
            body = ""
            body_is_html = False
        else:
            body = body_part.get_content()
            body_is_html = body_part.get_content_type() == "text/html"

        # Build a clean HTML structure combining headers and body
        html_content = Template(html_template).substitute(
            subject=escape(headers.subject),
            sender=escape(headers.sender),
            recipient=escape(headers.recipient),
            date=escape(headers.date),
            body=body if body_is_html else f"<pre>{escape(body)}</pre>",
        )

        # Convert the combined HTML into PDF bytes.
        # Passing 'False' instead of a file path forces pdfkit to return bytes
        pdf_bytes = pdfkit.from_string(html_content, False, options=options)

        # Write the generated PDF bytes directly into the output ZIP.
        # Strip the .eml extension and add .pdf
        pdf_filename = filename[:-4] + ".pdf"
        out_zip.writestr(pdf_filename, pdf_bytes)
        converted += 1

        click.echo(f"Success: {pdf_filename}")

    return converted


@click.command("zip-eml-to-pdf")
@click.argument("input_zip")
@click.argument("output_zip")
def zip_eml_to_pdf_command(input_zip: str, output_zip: str) -> None:
    """Convert EML files in a ZIP to PDFs in a new ZIP."""
    click.echo(f"Reading from: {input_zip}")
    click.echo(f"Writing to: {output_zip}")

    converted = convert_eml_zip_to_pdf(input_zip, output_zip)
    if converted:
        click.echo(f"\nBatch complete! Your converted files are saved in {output_zip!r}.")
