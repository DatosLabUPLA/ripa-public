#!/usr/bin/env python3
import argparse
import sys
import subprocess
import json
from typing import List, Set, Tuple
import shutil

from google.cloud import bigquery


def load_emails(emails_arg: List[str], emails_file: str | None) -> Set[str]:
    """Lee correos desde CLI o archivo y devuelve un set único."""
    emails: Set[str] = set()
    if emails_arg:
        for chunk in emails_arg:
            for e in chunk.split(","):
                e = e.strip()
                if e:
                    emails.add(e)
    if emails_file:
        with open(emails_file, "r", encoding="utf-8") as f:
            for line in f:
                e = line.strip()
                if e:
                    emails.add(e)
    # Validación simple
    bad = [e for e in emails if "@" not in e]
    if bad:
        raise ValueError(f"Correos inválidos: {bad}")
    return emails


def ensure_project_iam(project_id: str, emails: Set[str], dry_run: bool, remove_job_user: bool, prune_extra: bool = False):
    """Otorga roles/bigquery.metadataViewer a nivel proyecto y (opcional) remueve jobUser."""
    # Check for gcloud in multiple ways on Windows
    gcloud_path = shutil.which("gcloud")
    if gcloud_path is None:
        # Try common Windows locations
        import os
        possible_paths = [
            "gcloud.cmd",
            "C:\\Program Files (x86)\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd",
            "C:\\Program Files\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd",
            "C:\\Program Files (x86)\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd",
            os.path.expanduser("~\\AppData\\Local\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd")
        ]
        for path in possible_paths:
            if shutil.which(path) or (os.path.isabs(path) and os.path.exists(path)):
                gcloud_path = path
                break
    
    if gcloud_path is None:
        print("[WARN] gcloud no está instalado o no se encuentra en PATH; omito actualización de IAM de proyecto.", file=sys.stderr)
        print("[INFO] Para instalar gcloud CLI, visita: https://cloud.google.com/sdk/docs/install", file=sys.stderr)
        return

    # Si prune_extra está activado, primero obtenemos los usuarios actuales con metadataViewer
    current_users = set()
    if prune_extra:
        try:
            get_cmd = [gcloud_path, "projects", "get-iam-policy", project_id, "--format=json", "--quiet"]
            result = subprocess.run(get_cmd, check=True, capture_output=True, text=True)
            policy = json.loads(result.stdout)
            
            for binding in policy.get("bindings", []):
                if binding.get("role") == "roles/bigquery.metadataViewer":
                    for member in binding.get("members", []):
                        if member.startswith("user:"):
                            current_users.add(member[5:])  # Remove "user:" prefix
            
            # Usuarios a remover (que tienen el rol pero no están en la lista deseada)
            users_to_remove = current_users - emails
            for e in sorted(users_to_remove):
                member = f"user:{e}"
                rm_cmd = [
                    gcloud_path, "projects", "remove-iam-policy-binding", project_id,
                    "--member", member, "--role", "roles/bigquery.metadataViewer", "--quiet",
                ]
                print(f"[PROJECT IAM] Remover metadataViewer en {project_id} para {e}")
                if not dry_run:
                    try:
                        result = subprocess.run(rm_cmd, check=False, capture_output=True, text=True)
                        if result.returncode != 0 and "not found" not in result.stderr.lower():
                            print(f"[WARN] Error removiendo metadataViewer para {e}: {result.stderr.strip()}", file=sys.stderr)
                    except FileNotFoundError:
                        print(f"[ERROR] No se pudo ejecutar gcloud. Verifica la instalación.", file=sys.stderr)
                        return
                        
        except (subprocess.CalledProcessError, json.JSONDecodeError) as e:
            print(f"[WARN] No se pudo obtener la política IAM actual: {e}", file=sys.stderr)

    # Añadir usuarios que necesitan el rol
    for e in sorted(emails):
        member = f"user:{e}"
        add_cmd = [
            gcloud_path, "projects", "add-iam-policy-binding", project_id,
            "--member", member, "--role", "roles/bigquery.metadataViewer", "--quiet",
        ]
        print(f"[PROJECT IAM] Asegurar metadataViewer en {project_id} para {e}")
        if not dry_run:
            try:
                result = subprocess.run(add_cmd, check=False, capture_output=True, text=True)
                if result.returncode != 0:
                    print(f"[WARN] Error ejecutando gcloud para {e}: {result.stderr.strip()}", file=sys.stderr)
            except FileNotFoundError:
                print(f"[ERROR] No se pudo ejecutar gcloud. Verifica la instalación.", file=sys.stderr)
                return

        if remove_job_user:
            rm_cmd = [
                gcloud_path, "projects", "remove-iam-policy-binding", project_id,
                "--member", member, "--role", "roles/bigquery.jobUser", "--quiet",
            ]
            print(f"[PROJECT IAM] Remover jobUser (si existe) en {project_id} para {e}")
            if not dry_run:
                try:
                    result = subprocess.run(rm_cmd, check=False, capture_output=True, text=True)
                    if result.returncode != 0 and "not found" not in result.stderr.lower():
                        print(f"[WARN] Error removiendo jobUser para {e}: {result.stderr.strip()}", file=sys.stderr)
                except FileNotFoundError:
                    print(f"[ERROR] No se pudo ejecutar gcloud. Verifica la instalación.", file=sys.stderr)
                    return


def reconcile_dataset_access(
    client: bigquery.Client,
    dataset: bigquery.Dataset,
    desired_emails: Set[str],
    prune_extra_user_readers: bool,
) -> Tuple[int, int]:
    """Sincroniza READERs en el dataset. Devuelve (añadidos, removidos)."""
    current: List[bigquery.AccessEntry] = list(dataset.access_entries)

    # Identificar lectores de tipo usuario
    existing_user_readers = {
        e.entity_id
        for e in current
        if e.entity_type == "userByEmail" and e.role.upper() == "READER"
    }

    to_add = sorted(desired_emails - existing_user_readers)
    to_remove = sorted(existing_user_readers - desired_emails) if prune_extra_user_readers else []

    new_entries: List[bigquery.AccessEntry] = []
    for e in current:
        if (
            prune_extra_user_readers
            and e.entity_type == "userByEmail"
            and e.role.upper() == "READER"
            and e.entity_id in to_remove
        ):
            continue  # Omitimos lectores sobrantes
        new_entries.append(e)

    # Añadimos los que faltan
    for email in to_add:
        new_entries.append(
            bigquery.AccessEntry(role="READER", entity_type="userByEmail", entity_id=email)
        )

    changed = (
        len(new_entries) != len(current)
        or any(
            ne != ce
            for ne, ce in zip(
                sorted(new_entries, key=lambda x: (x.entity_type, x.entity_id or "", x.role)),
                sorted(current, key=lambda x: (x.entity_type, x.entity_id or "", x.role)),
            )
        )
    )

    if changed:
        dataset.access_entries = new_entries
        client.update_dataset(dataset, ["access_entries"])

    return len(to_add), len(to_remove)


def main():
    parser = argparse.ArgumentParser(
        description="Sincroniza permisos de lectura (dataset) en BigQuery."
    )
    parser.add_argument(
        "--project", default="ripa-public", help="ID del proyecto fuente (default: ripa-public)"
    )
    parser.add_argument("--emails-file", help="Ruta a archivo con correos (uno por línea)")
    parser.add_argument("--emails", nargs="*", help="Correos separados por espacio o comas")
    parser.add_argument(
        "--prune-extra",
        action="store_true",
        help="Quita accesos user READER no listados (modo 'sync' estricto)",
    )
    parser.add_argument(
        "--update-project-iam",
        action="store_true",
        help="Otorga roles/bigquery.metadataViewer a los correos en el proyecto (vía gcloud)",
    )
    parser.add_argument(
        "--remove-job-user",
        action="store_true",
        help="Al actualizar IAM de proyecto, intenta remover roles/bigquery.jobUser",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Muestra cambios pero NO aplica (solo aplica a IAM de proyecto y datasets)",
    )
    args = parser.parse_args()

    desired = load_emails(args.emails or [], args.emails_file)
    if not desired:
        print("No se cargaron correos. Usá --emails o --emails-file.", file=sys.stderr)
        sys.exit(2)

    client = bigquery.Client(project=args.project)

    # IAM de proyecto (opcional)
    if args.update_project_iam:
        ensure_project_iam(
            args.project,
            desired,
            dry_run=args.dry_run,
            remove_job_user=args.remove_job_user,
            prune_extra=args.prune_extra,
        )

    # Recorremos datasets
    total_added = total_removed = 0
    datasets_iter = list(client.list_datasets(args.project))
    for ds_item in datasets_iter:
        ds_id = f"{args.project}.{ds_item.dataset_id}"
        dataset = client.get_dataset(ds_id)
        added, removed = reconcile_dataset_access(
            client, dataset, desired, prune_extra_user_readers=args.prune_extra
        )
        total_added += added
        total_removed += removed
        print(f"[DATASET] {ds_id}: +{added} añadidos, -{removed} removidos")

    print("\nResumen:")
    print(f"  Datasets procesados: {len(datasets_iter)}")
    print(f"  Lectores añadidos:   {total_added}")
    print(f"  Lectores removidos:  {total_removed}")
    if args.dry_run:
        print("\n(DRY-RUN activo: los cambios de IAM y datasets NO se aplicaron)")


if __name__ == "__main__":
    main()
