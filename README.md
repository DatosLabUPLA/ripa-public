# ripa-public

Script para sincronizar permisos de lectura en datasets de BigQuery y gestionar IAM a nivel de proyecto.

## Prerrequisitos

1. **Instalar Google Cloud SDK**
   - Descargar desde: https://cloud.google.com/sdk/docs/install
   - Asegurar que `gcloud` esté en el PATH del sistema

2. **Instalar dependencias de Python**
   ```bash
   pip install -r requirements.txt
   ```

3. **Autenticación con Google Cloud**
   ```bash
   gcloud auth application-default login
   ```

## Gestión de Usuarios

### Agregar o Modificar Usuarios

Existen dos formas de especificar los usuarios:

#### Opción 1: Archivo de correos (recomendado)
Edita el archivo `emails.txt` y añade un correo electrónico por línea:

```
usuario1@ejemplo.com
usuario2@ejemplo.com
usuario3@ejemplo.com
```

#### Opción 2: Correos por línea de comandos
Puedes especificar correos directamente en el comando:

```bash
python main.py --emails "usuario1@ejemplo.com" "usuario2@ejemplo.com"
```

O separados por comas:
```bash
python main.py --emails "usuario1@ejemplo.com,usuario2@ejemplo.com"
```

### Eliminar Usuarios

Para eliminar usuarios del acceso:
1. Quítalos del archivo `emails.txt` o de la lista de `--emails`
2. Ejecuta el script con la opción `--prune-extra` para remover accesos no listados

## Ejecución del Script

### Opciones de Comando

- `--project`: ID del proyecto (default: `ripa-public`)
- `--emails-file`: Ruta al archivo con correos electrónicos
- `--emails`: Lista de correos por línea de comandos
- `--prune-extra`: Elimina accesos de usuarios no listados (modo sync estricto)
- `--update-project-iam`: Otorga `roles/bigquery.metadataViewer` a nivel proyecto
- `--remove-job-user`: Remueve `roles/bigquery.jobUser` al actualizar IAM
- `--dry-run`: Modo de prueba (no aplica cambios)

### Ejemplos de Uso

#### 1. Ejecutar en modo de prueba (recomendado primero)
```bash
python main.py --project ripa-public --emails-file emails.txt --update-project-iam --remove-job-user --prune-extra --dry-run
```

#### 2. Sincronización completa con archivo de correos
```bash
python main.py --project ripa-public --emails-file emails.txt --update-project-iam --remove-job-user --prune-extra
```

#### 3. Solo actualizar datasets (sin IAM de proyecto)
```bash
python main.py --project ripa-public --emails-file emails.txt --prune-extra
```

#### 4. Sincronización estricta (elimina usuarios no listados)
```bash
python main.py --project ripa-public --emails-file emails.txt --prune-extra
```

#### 5. Usar correos por línea de comandos
```bash
python main.py --project ripa-public --emails "usuario@ejemplo.com" --update-project-iam
```

## ¿Qué hace el script?

1. **A nivel de datasets**: 
   - Otorga permisos de `READER` a los usuarios especificados en todos los datasets
   - Opcionalmente elimina usuarios no listados (con `--prune-extra`)

2. **A nivel de proyecto** (con `--update-project-iam`):
   - Otorga `roles/bigquery.metadataViewer` para que puedan ver metadatos
   - Opcionalmente remueve `roles/bigquery.jobUser` (con `--remove-job-user`)

## Resolución de Problemas

- **Error "gcloud no encontrado"**: Instala Google Cloud SDK y verifica que esté en el PATH
- **Error de autenticación**: Ejecuta `gcloud auth application-default login`
- **Correos inválidos**: Verifica que todos los correos contengan el símbolo "@"