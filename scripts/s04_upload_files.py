#!/usr/bin/env python3

import os
import argparse
import pandas as pd
import shutil
import subprocess
import time
from ruamel.yaml import YAML
from ena_utils import read_config, get_config_variable, write_config
import tempfile

def main():
    args = parse_args()

    config_file = args.config_path
    data = read_config(config_file)

    readmapping_table_wgs = get_config_variable(data, "readmapping_table_wgs", args.experiment_type)
    readmapping_table_amp = get_config_variable(data, "readmapping_table_amp", args.experiment_type)
    raw_data_dir_amp = get_config_variable(data,"raw_data_dir_amp",args.experiment_type)
    raw_data_dir_wgs = get_config_variable(data,"raw_data_dir_wgs",args.experiment_type)


    file_list = gather_files(
        experiment_type=args.experiment_type,
        nested=args.nested,
        readmapping_table_wgs=readmapping_table_wgs,
        readmapping_table_amp=readmapping_table_amp,
        raw_data_dir_amp=raw_data_dir_amp,
        raw_data_dir_wgs=raw_data_dir_wgs,
    )

    upload_files(
        file_list=file_list,
        username=args.username,
        interactive=args.interactive,
        dry_run=args.dry_run,
        aspera=args.aspera,
        password=args.password,
    )


def read_config(config_file: str):
    yaml = YAML(typ="safe")

    try:
        with open(config_file, "r") as file:
            data = yaml.load(file) or {}
    except FileNotFoundError:
        # If the file doesn't exist yet, start with a fresh dictionary
        data = {}

    with open(config_file, "r") as file:
        data = yaml.load(file)
    return data


def gather_files(
        experiment_type: str, 
        readmapping_table_wgs: str,
        readmapping_table_amp: str,
        raw_data_dir_amp: str,
        raw_data_dir_wgs: str,
        nested: bool
           )-> list:
    
    if experiment_type == "WGS":

        if not readmapping_table_wgs:
            raise ValueError("For WGS experiment, 'readmapping_table_wgs' must be provided in the config.")
        if not raw_data_dir_wgs:
            raise ValueError("For WGS experiment, 'raw_data_dir_wgs' must be provided in the config.")
        else:
            if not os.path.exists(raw_data_dir_wgs):
                raise FileNotFoundError(f"{raw_data_dir_wgs} does not exist!")
            else:
                samples_dir = raw_data_dir_wgs
                mapping_samples = readmapping_table_wgs
            
    elif experiment_type in ["16S","ITS","18S"]:

        if not readmapping_table_amp:
            raise ValueError("For f{experiment_type} experiment, 'readmapping_table_amplicon' must be provided in the config.")
        if not raw_data_dir_amp:
            raise ValueError("For f{experiment_type} experiment, 'raw_data_dir_amplicon' must be provided in the config.")
        else:
            if not os.path.exists(raw_data_dir_amp):
                raise FileNotFoundError(f"{raw_data_dir_amp} does not exist!")
            else:
                samples_dir = raw_data_dir_amp
                mapping_samples = readmapping_table_amp
    else:
        raise ValueError("Invalid experiment type. Must be either 'WGS' or '16S'.")
    

    exp_dir = os.path.abspath(samples_dir)
    table_mapping = pd.read_csv(mapping_samples, sep="\t")

    required_cols = ["r1","r2","sample_alias"]
    has_sample_id = "sample_id" in table_mapping.columns

    assert all(col in table_mapping.columns for col in required_cols), \
    f"Logic Error: One or more columns from {required_cols} are missing."

    if nested and not has_sample_id:
        raise ValueError("nested_folders=True requires an additional 'sample_id' column.")
    
    if not nested:
        print('\n[INFO] Assuming read files are in the same directory\n')
    
    else:
        print('\n[INFO] Sequence files are nested, proceeding to retrieve...\n')


    all_files = []
    for i in table_mapping.itertuples():

        base_path = os.path.join(exp_dir, str(i.sample_id)) if nested else exp_dir

        r1 = os.path.join(str(base_path),i.r1)
        r2 = os.path.join(str(base_path),i.r2)
 
        # 5. Immediate File Verification
        for f_path in [r1, r2]:
            if not os.path.exists(f_path):
                raise FileNotFoundError(f"Sequence file not found: {f_path}")
            
            all_files.append(f_path)
            size_file = os.path.getsize(f_path) / (1024 * 1024)

            print(f"- {f_path} ---- ({size_file:.2f} MB)")

    return all_files


def upload_files(file_list: list, username: str, interactive: bool, dry_run: bool,
                  aspera: bool = False, password: str = None) -> None:
    # NOTE (lftp/FTP path): ftp will ask for each file confirmation, to disable
    # interactive mode, issue the prompt command or use -i flag in ftp command.
    # Save credentials in netrc file.
    #
    # NOTE (aspera/ascli path): ascli's "server" plugin talks directly to the
    # SSH-based Aspera transfer server ENA exposes on webin.ebi.ac.uk:33001 -
    # the same server raw `ascp -P33001 ...` connects to. Unlike lftp, ascli
    # does not read credentials from netrc, so a password must be supplied
    # explicitly (via --password on the CLI, or by setting the WEBIN_PASSWORD
    # env var and reading it into args.password before calling this function).

    env = os.environ.copy()
    if aspera:
        if not password:
            raise ValueError(
                "A password is required for Aspera uploads (--password), "
                "since ascli does not read credentials from netrc."
            )

        ascp_path = shutil.which("ascp") or os.path.expanduser("~/.aspera/sdk/ascp")
        # <<< ADD THIS: build an env dict with the password injected >>> 
        env["ASPERA_SCP_PASS"] = password

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as tmp:
            tmp.write("\n".join(file_list) + "\n")
            manifest_path = tmp.name

        upload_command = [
            "ascp", "-QT", "-l300M", "-L-", \
            "--mode", "send", \
            "--host", "webin.ebi.ac.uk", \
            "--user", f"{username}", \
            f"--file-list={manifest_path}", \
            "."
        ]

    else:
        if interactive:
            mput_command = "mput " + " ".join(file_list) + "; bye"
        else:
            mput_command = "mput -c " + " ".join(file_list) + "; bye"

        upload_command = [
            "lftp",
            f"{username}@webin2.ebi.ac.uk",
            "-e", mput_command
        ]

    start_time = time.time()

    try:
        print('Uploading ...')
        if dry_run:
            # Mask the password in dry-run/printed output so it never ends up
            # in logs.
            printable_command = [
                "--password=****" if arg.startswith("--password=") else arg
                for arg in upload_command
            ]
            print(printable_command)
        else:
            subprocess.run(upload_command, check=True, text=True, env=env)

        print(f"First commmand run")

    except subprocess.CalledProcessError as e:
        raise SystemExit(f"Upload failed (exit code {e.returncode})")

    end_time = time.time()  # Record end time
    elapsed_time = end_time - start_time  # Compute duration

    hours = int(elapsed_time // 3600)
    minutes = int((elapsed_time % 3600) // 60)
    seconds = elapsed_time % 60

    print(f"Start Time: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(start_time))}")
    print(f"End Time: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(end_time))}")
    print(f"Total Duration: {hours}h {minutes}m {seconds:.2f}s")
    
    return None


def parse_args():
    parser = argparse.ArgumentParser("Uploading raw sequences")
    parser.add_argument("-s", "--config_path", 
                        help="config yaml file containing direcotries for the whole workflow.",
                        type=str
                        )
    parser.add_argument("-e", "--experiment_type",
                        help="Either 16S or metagenomics.",
                        type=str,
                        choices=["WGS", "16S", "ITS", "18S"]
    )
    parser.add_argument("-n", "--nested",
                        help="If sequences files are nested within each corrispective sample dir names",
                        action='store_true'
                        )
   
    parser.add_argument("-u", "--username",
                        help="User for the submission (e.g. user1).",
                        required=True,
			type=str
    )
    parser.add_argument("-i", "--interactive",
                        help="Whether to perform the upload in interactive mode.",
                        type=bool,
                        default=False
    )
    parser.add_argument("-z", "--dry_run", action='store_true',
                        help="Execute a dry_run with only printing the command.")

    parser.add_argument("--aspera", action='store_true',
                        help="Upload via Aspera (ascli) instead of lftp/mput.")

    parser.add_argument("-p", "--password",
                        type=str,
                        default=os.environ.get("WEBIN_PASSWORD"),
                        help="Webin password, required when --aspera is used. "
                             "Can also be set via the WEBIN_PASSWORD environment "
                             "variable to avoid passing it on the command line.")
    
    return parser.parse_args()


if __name__ == "__main__":
    main()
