#!/usr/bin/env python3
import argparse
import sys
import subprocess
import json
from typing import List, Set, Tuple
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
import time

from google.cloud import bigquery

# Configuración de roles de BigQuery (MODIFICA AQUÍ PARA CAMBIAR ROLES)
DESIRED_BIGQUERY_ROLES = [
    "roles/bigquery.dataViewer"
    # Puedes agregar más roles aquí, por ejemplo:
    # "roles/bigquery.metadataViewer",
    # "roles/bigquery.dataEditor",
]

# Lista completa de roles de BigQuery conocidos
ALL_BIGQUERY_ROLES = [
    "roles/bigquery.admin",
    "roles/bigquery.dataEditor", 
    "roles/bigquery.dataOwner",
    "roles/bigquery.dataViewer",
    "roles/bigquery.jobUser",
    "roles/bigquery.metadataViewer",
    "roles/bigquery.user",
    "roles/bigquery.readSessionUser",
    "roles/bigquery.connectionAdmin",
    "roles/bigquery.connectionUser",
    "roles/bigquery.resourceAdmin",
    "roles/bigquery.resourceEditor",
    "roles/bigquery.resourceViewer"
]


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


def find_gcloud_path():
    """Encuentra la ruta de gcloud en Windows de manera optimizada."""
    import os
    
    # Primero intentar el PATH del sistema
    gcloud_path = shutil.which("gcloud")
    if gcloud_path:
        return gcloud_path
    
    # Intentar ubicaciones comunes en Windows
    possible_paths = [
        "gcloud.cmd",
        "C:\\Program Files (x86)\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd",
        "C:\\Program Files\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd",
        os.path.expanduser("~\\AppData\\Local\\Google\\Cloud SDK\\google-cloud-sdk\\bin\\gcloud.cmd")
    ]
    
    for path in possible_paths:
        if shutil.which(path) or (os.path.isabs(path) and os.path.exists(path)):
            return path
    
    return None


def get_current_iam_policy(gcloud_path: str, project_id: str):
    """Obtiene la política IAM actual del proyecto."""
    try:
        get_cmd = [gcloud_path, "projects", "get-iam-policy", project_id, "--format=json", "--quiet"]
        result = subprocess.run(get_cmd, check=True, capture_output=True, text=True)
        return json.loads(result.stdout)
    except (subprocess.CalledProcessError, json.JSONDecodeError) as e:
        print(f"[WARN] No se pudo obtener la política IAM actual: {e}", file=sys.stderr)
        return None


def execute_iam_command(gcloud_path: str, cmd: List[str], operation: str, user: str, role: str, dry_run: bool) -> bool:
    """Ejecuta un comando de IAM y maneja errores de manera consistente."""
    if dry_run:
        return True
    
    try:
        result = subprocess.run(cmd, check=False, capture_output=True, text=True)
        if result.returncode != 0:
            # Solo mostrar warning si no es un error esperado
            if "not found" not in result.stderr.lower() and "already exists" not in result.stderr.lower():
                print(f"[WARN] Error en {operation} {role} para {user}: {result.stderr.strip()}", file=sys.stderr)
            return False
        return True
    except FileNotFoundError:
        print(f"[ERROR] No se pudo ejecutar gcloud. Verifica la instalación.", file=sys.stderr)
        return False


def ensure_project_iam(project_id: str, emails: Set[str], dry_run: bool, remove_job_user: bool, prune_extra: bool = False):
    """Otorga roles específicos de BigQuery y remueve cualquier otro rol de BigQuery no deseado."""
    gcloud_path = find_gcloud_path()
    if gcloud_path is None:
        print("[WARN] gcloud no está instalado o no se encuentra en PATH; omito actualización de IAM de proyecto.", file=sys.stderr)
        print("[INFO] Para instalar gcloud CLI, visita: https://cloud.google.com/sdk/docs/install", file=sys.stderr)
        return

    # Obtener política IAM actual una sola vez
    policy = get_current_iam_policy(gcloud_path, project_id)
    if policy is None:
        return

    # Mapear usuarios actuales por rol
    current_users_by_role = {role: set() for role in ALL_BIGQUERY_ROLES}
    
    for binding in policy.get("bindings", []):
        role = binding.get("role")
        if role in ALL_BIGQUERY_ROLES:
            for member in binding.get("members", []):
                if member.startswith("user:"):
                    current_users_by_role[role].add(member[5:])  # Remove "user:" prefix

    # Preparar listas de operaciones para hacer batch
    operations_to_perform = []

    # Si prune_extra está activado, remover usuarios que no están en la lista deseada
    if prune_extra:
        for role in DESIRED_BIGQUERY_ROLES:
            users_to_remove = current_users_by_role[role] - emails
            for user in sorted(users_to_remove):
                operations_to_perform.append(('remove', user, role, 'no está en lista'))

    # Para cada usuario deseado
    for user in sorted(emails):
        # Agregar roles deseados (solo si no los tiene)
        for role in DESIRED_BIGQUERY_ROLES:
            if user not in current_users_by_role[role]:
                operations_to_perform.append(('add', user, role, 'asegurar'))

        # Remover roles no deseados (solo si los tiene)
        unwanted_roles = set(ALL_BIGQUERY_ROLES) - set(DESIRED_BIGQUERY_ROLES)
        for role in unwanted_roles:
            if user in current_users_by_role[role]:
                operations_to_perform.append(('remove', user, role, 'no deseado'))

    # Ejecutar todas las operaciones
    for operation, user, role, reason in operations_to_perform:
        member = f"user:{user}"
        role_name = role.split('/')[-1]
        
        if operation == 'add':
            cmd = [gcloud_path, "projects", "add-iam-policy-binding", project_id,
                   "--member", member, "--role", role, "--quiet"]
            print(f"[PROJECT IAM] Asegurar {role_name} en {project_id} para {user}")
        else:  # remove
            cmd = [gcloud_path, "projects", "remove-iam-policy-binding", project_id,
                   "--member", member, "--role", role, "--quiet"]
            print(f"[PROJECT IAM] Remover {role_name} en {project_id} para {user} ({reason})")
        
        execute_iam_command(gcloud_path, cmd, operation, user, role_name, dry_run)


def process_single_dataset(client: bigquery.Client, project_id: str, dataset_id: str, desired_emails: Set[str], prune_extra: bool) -> Tuple[str, int, int]:
    """Procesa un solo dataset y devuelve resultados."""
    ds_id = f"{project_id}.{dataset_id}"
    try:
        dataset = client.get_dataset(ds_id)
        added, removed = reconcile_dataset_access(client, dataset, desired_emails, prune_extra)
        return ds_id, added, removed
    except Exception as e:
        print(f"[ERROR] Error procesando dataset {ds_id}: {e}", file=sys.stderr)
        return ds_id, 0, 0


def reconcile_dataset_access(
    client: bigquery.Client,
    dataset: bigquery.Dataset,
    desired_emails: Set[str],
    prune_extra_user_readers: bool,
) -> Tuple[int, int]:
    """Sincroniza READERs en el dataset. Devuelve (añadidos, removidos)."""
    current: List[bigquery.AccessEntry] = list(dataset.access_entries)

    # Identificar lectores de tipo usuario (optimizado)
    existing_user_readers = {
        e.entity_id for e in current
        if e.entity_type == "userByEmail" and e.role.upper() == "READER"
    }

    to_add = desired_emails - existing_user_readers
    to_remove = existing_user_readers - desired_emails if prune_extra_user_readers else set()

    # Solo hacer cambios si es necesario
    if not to_add and not to_remove:
        return 0, 0

    # Construir nueva lista de entradas de manera optimizada
    new_entries = [
        e for e in current
        if not (prune_extra_user_readers and 
                e.entity_type == "userByEmail" and 
                e.role.upper() == "READER" and 
                e.entity_id in to_remove)
    ]

    # Añadir los nuevos usuarios
    new_entries.extend([
        bigquery.AccessEntry(role="READER", entity_type="userByEmail", entity_id=email)
        for email in to_add
    ])

    # Aplicar cambios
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
        help="Sincroniza roles de BigQuery: otorga roles deseados y remueve cualquier otro rol de BigQuery",
    )
    parser.add_argument(
        "--remove-job-user",
        action="store_true",
        help="(Obsoleto: ahora siempre se remueven metadataViewer y jobUser automáticamente)",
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
    start_time = time.time()
    if args.update_project_iam:
        print(f"[INFO] Actualizando IAM de proyecto para {len(desired)} usuarios...")
        ensure_project_iam(
            args.project,
            desired,
            dry_run=args.dry_run,
            remove_job_user=args.remove_job_user,
            prune_extra=args.prune_extra,
        )
        iam_time = time.time() - start_time
        print(f"[INFO] IAM de proyecto completado en {iam_time:.2f}s")

    # Procesar datasets de manera optimizada
    datasets_start = time.time()
    datasets_iter = list(client.list_datasets(args.project))
    
    if not datasets_iter:
        print("[INFO] No se encontraron datasets en el proyecto.")
        return

    print(f"[INFO] Procesando {len(datasets_iter)} datasets...")
    
    total_added = total_removed = 0
    
    # Procesar datasets en paralelo para mejorar rendimiento
    max_workers = min(5, len(datasets_iter))  # Máximo 5 workers para evitar rate limits
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Enviar todas las tareas
        future_to_dataset = {
            executor.submit(process_single_dataset, client, args.project, ds_item.dataset_id, desired, args.prune_extra): ds_item.dataset_id
            for ds_item in datasets_iter
        }
        
        # Procesar resultados conforme van completándose
        for future in as_completed(future_to_dataset):
            dataset_id = future_to_dataset[future]
            try:
                ds_id, added, removed = future.result()
                total_added += added
                total_removed += removed
                print(f"[DATASET] {ds_id}: +{added} añadidos, -{removed} removidos")
            except Exception as e:
                print(f"[ERROR] Error procesando dataset {dataset_id}: {e}", file=sys.stderr)

    datasets_time = time.time() - datasets_start
    total_time = time.time() - start_time

    print(f"\nResumen:")
    print(f"  Datasets procesados: {len(datasets_iter)}")
    print(f"  Lectores añadidos:   {total_added}")
    print(f"  Lectores removidos:  {total_removed}")
    print(f"  Tiempo total:        {total_time:.2f}s")
    print(f"  Tiempo datasets:     {datasets_time:.2f}s")
    if args.dry_run:
        print(f"\n(DRY-RUN activo: los cambios de IAM y datasets NO se aplicaron)")


if __name__ == "__main__":
    main()
