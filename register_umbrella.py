#!/usr/bin/env python3
"""
Register (ADD) or update (MODIFY) an ENA umbrella study.

Reads the fields from config.yaml, fills the templates in template_dir
(submission_ADD/MOD.xml, umbrella_ADD/MOD.xml), writes the filled XMLs and
the receipt next to config.yaml, and submits them with curl.

Examples:
    python register_umbrella.py -s config.yaml -u Webin-XXXXX:password -x null   # dry run
    python register_umbrella.py -s config.yaml -u Webin-XXXXX:password -x n      # TEST partition
    python register_umbrella.py -s config.yaml -u Webin-XXXXX:password -x y      # PERMANENT
"""

import argparse
import os
import subprocess
import sys
from xml.sax.saxutils import escape

from bs4 import BeautifulSoup

from scripts.ena_utils import read_config, get_config_variable

URL_PERMANENT = "https://www.ebi.ac.uk/ena/submit/drop-box/submit/"
URL_TEST = "https://wwwdev.ebi.ac.uk/ena/submit/drop-box/submit/"

CHILD_BLOCK = """          <RELATED_PROJECT>
            <CHILD_PROJECT accession="{accession}"/>
          </RELATED_PROJECT>"""


def main():
    args = parse_args()

    config_file = os.path.abspath(args.config_path)
    config_dir = os.path.dirname(config_file)
    data = read_config(config_file)

    submission_type = get_config_variable(data, "submission_type").upper()
    if submission_type == "MOD":
        submission_type = "MODIFY"
    if submission_type not in ("ADD", "MODIFY"):
        sys.exit("[!] submission_type must be ADD or MODIFY")

    template_dir = get_config_variable(data, "template_dir")

    registration_type = None if args.registration_type == "null" else args.registration_type

    submission_path, umbrella_path = fill_templates(data, template_dir, config_dir, submission_type)

    receipt_path = register_umbrella(
        submission_path=submission_path,
        umbrella_path=umbrella_path,
        output_dir=config_dir,
        alias=get_config_variable(data, "alias"),
        submission_type=submission_type,
        children=data.get("children") or [],
        user_password=args.user_password,
        registration_type=registration_type,
    )
    if receipt_path:
        print(f"[+][+][+] Receipt: {receipt_path}")


def fill_templates(data: dict, template_dir: str, output_dir: str, submission_type: str) -> tuple:
    """Replace the {{PLACEHOLDERS}} in the templates and write the filled XMLs next to the config."""
    suffix = "ADD" if submission_type == "ADD" else "MOD"
    print(f"[INFO] Preparing umbrella in {submission_type} mode")

    children = data.get("children") or []
    if not children:
        sys.exit("[!] List at least one child accession under 'children'")

    values = {
        "{{ALIAS}}": escape(str(get_config_variable(data, "alias"))),
        "{{TITLE}}": escape(str(get_config_variable(data, "title"))),
        "{{DESCRIPTION}}": escape(str(get_config_variable(data, "description")).strip()),
        "{{CENTER_NAME}}": escape(str(data.get("center_name") or "")),
        "{{CHILDREN}}": "\n".join(CHILD_BLOCK.format(accession=escape(str(c))) for c in children),
    }
    if submission_type == "ADD":
        values["{{RELEASE_DATE}}"] = escape(str(get_config_variable(data, "release_date")))

    outputs = []
    for name in (f"submission_{suffix}.xml", f"umbrella_{suffix}.xml"):
        template_path = os.path.join(template_dir, name)
        if not os.path.exists(template_path):
            raise FileNotFoundError(f"Template not found: {template_path}")

        with open(template_path, "r", encoding="utf-8") as f:
            content = f.read()
        for placeholder, value in values.items():
            content = content.replace(placeholder, value)
        if "{{" in content:
            sys.exit(f"[!] Unfilled placeholder left in {name}: check the template and config")

        out_name = "submission.xml" if name.startswith("submission") else "umbrella.xml"
        out_path = os.path.join(output_dir, out_name)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"[+] Written {out_path}")
        outputs.append(out_path)

    return outputs[0], outputs[1]


def register_umbrella(
    submission_path: str,
    umbrella_path: str,
    output_dir: str,
    alias: str,
    submission_type: str,
    children: list,
    user_password: str,
    registration_type: str,
) -> str:

    # --- Preview-only mode ---
    if not registration_type:
        print("[INFO] Dry run: XML files written, NOTHING submitted to ENA.")
        return None

    normalized = registration_type.lower()
    if normalized in ["y", "yes"]:
        url = URL_PERMANENT
        permanent = True
        print("[STEP0][+] Submitting to PERMANENT partition ..")
    else:
        url = URL_TEST
        permanent = False
        print("[STEP0][+] Submitting to TEST partition ..")

    # One receipt per mode and partition, e.g. myalias_ena_umbrella_receipt_ADD_test.xml
    partition = "permanent" if permanent else "test"
    output_path = os.path.join(
        output_dir, f"{alias}_ena_umbrella_receipt_{submission_type}_{partition}.xml"
    )
    if os.path.exists(output_path):
        raise FileExistsError(f"Il file '{output_path}' esiste già e non deve essere sovrascritto!")

    command = [
        "curl",
        "-u", user_password,
        "-F", f"SUBMISSION=@{submission_path}",
        "-F", f"PROJECT=@{umbrella_path}",
        "-o", output_path,
        url,
    ]
    try:
        subprocess.run(command, check=True, text=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        print(f"[!] curl error: {e.stderr}")
        sys.exit(1)

    message = receipt_output_handling(output_path)
    if message["success"]:
        where = "PERMANENT (production)" if permanent else "TEST (discarded within 24 h)"
        umbrella = ", ".join(message["accessions"]) or alias
        if submission_type == "ADD":
            print(f"[+][+] NEW umbrella study registered in {where}: {umbrella}")
            print("[+]    Child projects linked to it:")
        else:
            print(f"[+][+] EXISTING umbrella study updated in {where}: {umbrella}")
            print("[+]    Child projects added to it (already registered, not created by this script):")
        for child in children:
            print(f"         - {child}")
    else:
        print("\n".join(f"[!] {k} --> {v}" for k, v in message.items()))
        print("Exiting....")
        sys.exit(1)

    return output_path


def receipt_output_handling(receipt_path: str) -> dict:
    """Parse the ENA receipt and return success, message, errors, info and project accessions."""
    with open(receipt_path, "r", encoding="utf-8") as f:
        soup = BeautifulSoup(f.read(), "xml")

    receipt = soup.find("RECEIPT")
    if receipt is None:
        return {"success": False, "message": "No RECEIPT in the response (wrong credentials?)",
                "errors": [], "info": [], "accessions": []}

    success = receipt.get("success", "false").lower() == "true"
    errors = [err.text for err in soup.find_all("ERROR")]
    info = [inf.text for inf in soup.find_all("INFO")]
    accessions = []
    for project in soup.find_all("PROJECT"):
        ext = project.find("EXT_ID")
        line = f"{project.get('alias')}: {project.get('accession')}"
        if ext is not None:
            line += f" / {ext.get('accession')}"
        accessions.append(line)

    if success:
        message = "Submission successful. No errors reported."
    else:
        message = "Submission failed. See error messages." if errors else "Submission failed. No specific errors reported."

    return {"success": success, "message": message, "errors": errors, "info": info, "accessions": accessions}


def parse_args():
    parser = argparse.ArgumentParser("Register ENA umbrella study")
    parser.add_argument(
        "-s", "--config_path",
        help="config yaml file with the umbrella fields and template_dir.",
        required=True,
        type=str,
    )
    parser.add_argument(
        "-u", "--user_password",
        help="User and password for the submission (e.g. Webin-12345:password1234).",
        required=True,
        type=str,
    )
    parser.add_argument(
        "-x", "--registration_type",
        help="'y'/'yes' for permanent; 'n'/'no' for test; 'null' for dry run (default).",
        type=str,
        default="null",
        choices=["y", "yes", "n", "no", "null"],
    )
    return parser.parse_args()


if __name__ == "__main__":
    main()