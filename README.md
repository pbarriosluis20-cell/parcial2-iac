# Parcial 2 – Implementación de Arquitectura en IaC (AWS)

Implementación de la arquitectura del Parcial 1 (tienda en línea) con **AWS CloudFormation**.

| Requisito del parcial | Cómo se cumple | Dónde está |
|---|---|---|
| Redes, subredes y balanceadores | VPC en 2 AZ, 2 subredes públicas + 2 privadas, IGW, NAT Gateway, endpoint S3, Application Load Balancer | `infra/02-infraestructura.yaml` secciones 1–3 |
| App en contenedores | Imagen en ECR, ECS Fargate con 2 tareas (una por AZ), autoescalado 2–4 por CPU | `app/`, `infra/01-ecr.yaml`, sección 7 |
| Base de datos gestionada | Amazon RDS for PostgreSQL privado, cifrado, con clave en Secrets Manager | sección 4 |
| Pipeline de CI/CD | GitHub Actions: lint + pruebas → build → push a ECR → deploy a ECS → frontend a S3 | `.github/workflows/deploy.yml`, sección 10 |
| Logs y alertas básicas | CloudWatch Logs, 7 alarmas → correo por SNS, filtro de errores en logs, dashboard, presupuesto | sección 8–9 |

---

## 1. Arquitectura implementada

```mermaid
flowchart LR
    U([Usuario]):::ext
    GH([GitHub Actions<br/>CI/CD]):::cicd

    subgraph AWS["AWS · us-east-2"]
        S3F[S3<br/>frontend estático]:::s3
        ECR[(ECR<br/>imágenes)]:::cont
        subgraph VPC["VPC 10.0.0.0/16"]
            subgraph PUB["Subredes públicas (AZ-a, AZ-b)"]
                ALB[Application<br/>Load Balancer]:::red
                NAT[NAT Gateway]:::red
            end
            subgraph PRIV["Subredes privadas (AZ-a, AZ-b)"]
                T1[Tarea Fargate 1]:::cont
                T2[Tarea Fargate 2]:::cont
                RDS[(RDS PostgreSQL)]:::bd
            end
        end
        SM[Secrets Manager]:::seg
        CW[CloudWatch<br/>logs · alarmas · dashboard]:::mon
        SNS[SNS<br/>correo]:::mon
        S3I[S3 imágenes<br/>privado]:::s3
    end

    U -->|HTTP| S3F
    U -->|API| ALB
    ALB --> T1 & T2
    T1 & T2 -->|5432 SSL| RDS
    T1 & T2 -.->|clave BD| SM
    T1 & T2 -.-> S3I
    T1 & T2 -.->|logs| CW
    CW --> SNS
    T1 & T2 -.->|salida| NAT
    GH -->|OIDC + push| ECR
    GH -->|deploy| T1
    GH -->|sync| S3F

    classDef ext fill:#e8eaed,stroke:#5f6368,color:#202124
    classDef cicd fill:#24292f,stroke:#24292f,color:#ffffff
    classDef s3 fill:#e6f4ea,stroke:#1e8e3e,color:#0d3b1e
    classDef cont fill:#fff4e5,stroke:#e8710a,color:#4a2600
    classDef red fill:#e8f0fe,stroke:#1a73e8,color:#0b2a5b
    classDef bd fill:#f3e8fd,stroke:#8430ce,color:#2e0a52
    classDef seg fill:#fce8e6,stroke:#d93025,color:#5b0f0a
    classDef mon fill:#fef7e0,stroke:#f9ab00,color:#4a3500
```

**Cadena de seguridad de la red:** Internet → ALB (puerto 80) → contenedores (puerto 5000, solo desde el ALB) → RDS (puerto 5432, solo desde los contenedores). Ni los contenedores ni la base de datos tienen IP pública.

## 2. Estructura del proyecto

```
parcial2-iac/
├── app/                      # API Flask (backend de la tienda)
│   ├── app.py                # rutas: /, /health, /db, /api/productos
│   ├── Dockerfile            # python:3.12-slim + gunicorn, usuario sin privilegios
│   ├── requirements.txt
│   ├── requirements-dev.txt  # pytest y flake8 (solo para el pipeline)
│   └── tests/test_app.py     # 12 pruebas unitarias
├── frontend/index.html       # tienda estática (catálogo + formulario de admin)
├── infra/
│   ├── 01-ecr.yaml           # stack 1: repositorio de imágenes
│   └── 02-infraestructura.yaml  # stack 2: todo lo demás
├── .github/workflows/deploy.yml # pipeline CI/CD
└── docker-compose.yml        # prueba local antes de ir a AWS
```

**¿Por qué dos stacks?** El servicio de ECS necesita que la imagen ya exista en ECR al crearse. Si todo estuviera en una sola plantilla, el servicio intentaría arrancar con una imagen inexistente, fallaría y CloudFormation revertiría todo. Por eso primero se crea el repositorio, se sube la imagen `v1` y luego se crea el resto.

---

## 3. Explicación por partes (para entender y defender)

### 3.1 Red (sección 1 de la plantilla)
- **VPC `10.0.0.0/16`** con **4 subredes `/24`**: 2 públicas (`10.0.0.0`, `10.0.1.0`) y 2 privadas (`10.0.10.0`, `10.0.11.0`), repartidas en **2 zonas de disponibilidad** con `!GetAZs`. Si se cae un centro de datos, la otra zona sigue atendiendo (RNF1).
- **Internet Gateway**: da salida a Internet a las subredes públicas (donde viven el ALB y el NAT).
- **NAT Gateway**: los contenedores privados necesitan *salir* (descargar la imagen de ECR, leer el secreto, enviar logs), pero nadie de afuera debe poder *entrar*. El NAT permite solo tráfico de salida.
- **Endpoint de S3 (Gateway)**: es gratuito. Las capas de las imágenes de ECR se guardan en S3, así que se descargan por el endpoint y no pasan por el NAT, que cobra por GB.

### 3.2 Grupos de seguridad (sección 2)
Cada grupo solo acepta tráfico del grupo anterior (`SourceSecurityGroupId`), no de un rango de IPs. Aunque alguien consiguiera la IP privada de la base de datos, no podría conectarse si no está dentro del grupo de la app. Es el mismo principio del laboratorio de la red virtual (restringir el puerto 22 a una sola IP), pero aplicado entre capas.

### 3.3 Balanceador (sección 3)
- **ALB `internet-facing`** en las dos subredes públicas, escuchando en el puerto 80.
- **Target group de tipo `ip`**: Fargate usa el modo de red `awsvpc`, en el que cada tarea tiene su propia IP; por eso el destino son IPs y no instancias.
- **Health check `/health`**: si un contenedor no responde 200 tres veces seguidas, el ALB deja de enviarle tráfico y ECS lo reemplaza. `/health` **no** consulta la base de datos a propósito: si RDS tiene un problema, no se quiere que el ALB mate contenedores que están sanos.

### 3.4 Base de datos gestionada (sección 4)
- **RDS PostgreSQL** `db.t4g.micro`, 20 GB `gp3`, **cifrado en reposo**, **sin acceso público**, en las subredes privadas, con respaldo automático diario y logs de PostgreSQL enviados a CloudWatch.
- **`ManageMasterUserPassword: true`**: RDS genera la contraseña y la guarda en **Secrets Manager**. La contraseña no aparece en la plantilla, ni en GitHub, ni en la consola de ECS. La tarea la recibe al arrancar como variable `DB_PASSWORD` (bloque `Secrets` de la definición de tarea).
- La app se conecta con `sslmode=require`: los datos también viajan cifrados.
- **`MultiAZ: false`** por costo. En producción se pondría `true` para tener una réplica en la otra zona (duplica el precio).

### 3.5 S3 (sección 5)
- **Bucket del frontend**: hosting de sitio web estático. Solo se desbloquea la *política* pública de lectura (`s3:GetObject`), no las ACL.
- **Bucket de imágenes**: privado, con **versionado** y cifrado (igual que el laboratorio del bucket) y una regla de ciclo de vida que borra versiones viejas a los 30 días.

### 3.6 IAM (sección 6 y 10)
| Rol | Quién lo usa | Qué puede hacer |
|---|---|---|
| `RolEjecucionTarea` | El agente de ECS | Descargar la imagen, escribir logs y leer **solo** el secreto de la BD |
| `RolTarea` | El código de la app | Leer y escribir **solo** en el bucket de imágenes |
| `RolGitHubActions` | El pipeline | Subir imágenes **solo** a este repositorio de ECR, actualizar **solo** este servicio, publicar en el bucket del frontend |

**OIDC en vez de claves de acceso:** en el laboratorio Docker-Cloud se creó un usuario IAM con claves de acceso. Aquí GitHub pide credenciales temporales a AWS con un token firmado, y el rol solo acepta tokens que vengan de la rama `main` de **este** repositorio (condición `sub`). No hay ninguna clave guardada en GitHub que se pueda filtrar.

Tres acciones usan `Resource: "*"` (`ecr:GetAuthorizationToken`, `ecs:RegisterTaskDefinition`, `ecs:DescribeTaskDefinition`) porque AWS **no permite** restringirlas por recurso; está comentado en la plantilla.

### 3.7 ECS Fargate (sección 7)
- **Definición de tarea**: 0.25 vCPU y 0.5 GB, imagen de ECR, variables de conexión a la BD, secreto, logs con el driver `awslogs`.
- **Servicio**: 2 tareas en las subredes privadas, sin IP pública, registradas en el ALB.
- **Despliegue sin caída**: `MinimumHealthyPercent: 100` y `MaximumPercent: 200`. ECS levanta las tareas nuevas, espera a que pasen el health check y solo entonces apaga las viejas.
- **Circuit breaker con rollback**: si la versión nueva no arranca, ECS vuelve sola a la anterior.
- **Autoescalado**: mantiene la CPU promedio en 60 %, con un mínimo de 2 y un máximo de 4 tareas (el "pico de tráfico" de la tabla de costos del Parcial 1).

### 3.8 Logs y alertas (sección 8–9)
- **CloudWatch Logs** `/ecs/mi-tienda-dev` con retención de 7 días. Todo lo que la app imprime llega aquí.
- **Filtro de métricas**: cada línea con la palabra `ERROR` suma 1 a la métrica `ErroresAplicacion`. Así un log se convierte en una alarma.
- **Alarmas → SNS → correo**:

| Alarma | Se activa cuando |
|---|---|
| `errores-app` | Aparece al menos 1 `ERROR` en los logs en 5 minutos |
| `cpu-alta` | La CPU de ECS supera el 80 % durante 3 minutos |
| `tareas-caidas` | Corren menos de 2 tareas (Container Insights) |
| `destinos-no-sanos` | El ALB tiene contenedores que no pasan el health check |
| `errores-5xx` | 5 o más errores 5XX en un minuto |
| `rds-cpu-alta` | La CPU de RDS supera el 80 % |
| `rds-poco-espacio` | Quedan menos de 2 GB libres en RDS |

- **Dashboard** con CPU/memoria de ECS, peticiones y errores del ALB, latencia p95 y CPU/conexiones de RDS.
- **Presupuesto (Budgets)**: avisa por correo al 80 % del gasto real y cuando el pronóstico supera el 100 %.

### 3.9 Pipeline CI/CD
```
push a main ─► [CI] flake8 + pytest ─► [CD] docker build ─► push a ECR (tag = commit)
           ─► nueva revisión de la task definition ─► ECS rolling update (espera estabilidad)
           ─► smoke test contra el ALB (verifica que responde la versión nueva)
           ─► aws s3 sync del frontend
```
En un *pull request* solo corre la parte de CI (no despliega). La etiqueta de la imagen es el hash corto del commit, y la app lo devuelve en `GET /`. Así se puede **demostrar** qué versión está desplegada.

---

## 4. Guía paso a paso

> Todos los comandos son para la terminal de Linux, desde la carpeta `parcial2-iac/`. Si Docker requiere `sudo` en tu equipo (como en los labs anteriores), agrégalo a los comandos `docker`.

### Paso 0 – Requisitos
1. **AWS CLI configurado** con un usuario IAM (no la cuenta root) que tenga `AdministratorAccess`. CloudFormation tiene que crear VPC, roles IAM, RDS, etc., y el usuario del laboratorio Docker-Cloud solo tenía permisos de ECR. Al terminar, se elimina la clave de acceso.
   ```bash
   aws configure          # región: us-east-2, formato: json
   aws sts get-caller-identity
   ```
2. Docker, Git y una cuenta de GitHub.
3. Variables de la sesión:
   ```bash
   export AWS_REGION=us-east-2
   export PROYECTO=mi-tienda
   ```

### Paso 1 – Probar en local con Docker Compose
```bash
docker compose up --build -d
curl localhost:5000/            # {"estado":"ok", ...}
curl localhost:5000/db          # {"conexion":"exitosa", ...}
curl localhost:5000/api/productos
docker compose down
```
📸 **Captura 1:** respuesta de `/db` y `/api/productos` en local.

### Paso 2 – Stack 1: repositorio ECR y primera imagen
```bash
aws cloudformation deploy \
  --stack-name $PROYECTO-ecr \
  --template-file infra/01-ecr.yaml \
  --parameter-overrides ProjectName=$PROYECTO

URI=$(aws cloudformation describe-stacks --stack-name $PROYECTO-ecr \
  --query "Stacks[0].Outputs[?OutputKey=='RepositoryUri'].OutputValue" --output text)
echo $URI

aws ecr get-login-password | docker login --username AWS --password-stdin ${URI%/*}
docker build --build-arg APP_VERSION=v1 -t $URI:v1 app
docker push $URI:v1
```
> Si tu computadora es ARM (Mac M1/M2/M3), usa `docker build --platform linux/amd64 ...`, porque la tarea de Fargate está definida como `X86_64`.

📸 **Captura 2:** stack `mi-tienda-ecr` en `CREATE_COMPLETE` y la imagen `v1` en ECR con el resultado del escaneo.

### Paso 3 – Stack 2: toda la infraestructura
1. Revisa qué versión de PostgreSQL 16 está disponible:
   ```bash
   aws rds describe-db-engine-versions --engine postgres \
     --query "DBEngineVersions[?starts_with(EngineVersion,'16.')].EngineVersion" --output text
   ```
2. Revisa si la cuenta ya tiene el proveedor OIDC de GitHub (si la salida está vacía, usa `true`):
   ```bash
   aws iam list-open-id-connect-providers | grep token.actions || echo "no existe -> usar true"
   ```
3. Crea el repositorio **vacío** en GitHub (por ejemplo `parcial2-iac`) y anota tu usuario.
4. Despliega (tarda **15–20 minutos**, sobre todo por RDS):
   ```bash
   aws cloudformation deploy \
     --stack-name $PROYECTO-dev \
     --template-file infra/02-infraestructura.yaml \
     --capabilities CAPABILITY_NAMED_IAM \
     --parameter-overrides \
         ProjectName=$PROYECTO Env=dev ImageTag=v1 \
         AlertEmail=TU_CORREO \
         GitHubOwner=TU_USUARIO_GITHUB GitHubRepo=parcial2-iac \
         CreateGitHubOIDCProvider=true \
         DBEngineVersion=16.X
   ```
5. **Confirma la suscripción** en el correo que llega de AWS Notifications; si no, las alarmas no te llegan.
6. Mira las salidas:
   ```bash
   aws cloudformation describe-stacks --stack-name $PROYECTO-dev \
     --query "Stacks[0].Outputs" --output table
   ```

📸 **Captura 3:** stack en `CREATE_COMPLETE` (pestaña Recursos y pestaña Salidas).
📸 **Captura 4:** mapa de recursos de la VPC (VPC → *Resource map*), donde se ven las 4 subredes en 2 AZ.

### Paso 4 – Verificar la aplicación
```bash
salida() { aws cloudformation describe-stacks --stack-name $PROYECTO-dev \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
API=$(salida UrlApi); FRONT=$(salida BucketFrontend)

curl $API/            # versión v1
curl $API/db          # conexión exitosa a RDS
curl $API/api/productos

printf 'window.API_URL = "%s";\n' "$API" > frontend/config.js
aws s3 sync frontend/ s3://$FRONT/ --delete
salida UrlFrontend    # abre esta URL en el navegador
```
📸 **Captura 5:** `/db` respondiendo desde el ALB, que demuestra que la conexión a RDS es real.
📸 **Captura 6:** el sitio del frontend con el catálogo, después de agregar un producto.
📸 **Captura 7:** ECS → servicio con 2/2 tareas en *Running* en subredes privadas y el target group con 2 destinos *healthy*.
📸 **Captura 8:** RDS → instancia con *Acceso público: No* y *Cifrado: Habilitado*.

### Paso 5 – Configurar GitHub y probar el CI/CD
1. En GitHub: **Settings → Secrets and variables → Actions → Variables** y crea estas variables (no son secretos, por eso van en *Variables*):

   | Variable | Valor |
   |---|---|
   | `AWS_REGION` | `us-east-2` |
   | `AWS_ROLE_ARN` | salida `RolGitHubActions` |
   | `ECR_REPOSITORY` | `mi-tienda` |
   | `ECS_CLUSTER` | salida `ClusterEcs` |
   | `ECS_SERVICE` | salida `ServicioEcs` |
   | `TASK_FAMILY` | salida `FamiliaTarea` |
   | `FRONTEND_BUCKET` | salida `BucketFrontend` |
   | `API_URL` | salida `UrlApi` |

2. Sube el código:
   ```bash
   git init -b main
   git add .
   git commit -m "Parcial 2: infraestructura como codigo y pipeline"
   git remote add origin https://github.com/TU_USUARIO_GITHUB/parcial2-iac.git
   git push -u origin main
   ```
3. En la pestaña **Actions** se ven los dos jobs. Al terminar, `curl $API/` muestra como versión el hash del commit.
4. **Demostración de actualización automática:** cambia algo visible (por ejemplo, el título en `frontend/index.html` o un producto inicial en `app.py`), haz commit y push, y verifica que la nueva versión queda desplegada sin intervenir en AWS.

📸 **Captura 9:** ejecución del pipeline en verde con todos los pasos.
📸 **Captura 10:** `curl $API/` antes y después del push, con versiones diferentes.
📸 **Captura 11:** ECS → pestaña *Implementaciones*, con la nueva revisión de la definición de tarea.

### Paso 6 – Logs y alertas
```bash
# Logs en vivo de los contenedores
aws logs tail /ecs/$PROYECTO-dev --follow

# Probar que una alarma envía correo (cambia el estado a mano)
aws cloudwatch set-alarm-state --alarm-name $PROYECTO-dev-cpu-alta \
  --state-value ALARM --state-reason "Prueba manual de notificacion"

# Probar la alta disponibilidad: detener una tarea y ver que ECS la reemplaza
TAREA=$(aws ecs list-tasks --cluster $(salida ClusterEcs) --service-name $(salida ServicioEcs) \
  --query "taskArns[0]" --output text)
aws ecs stop-task --cluster $(salida ClusterEcs) --task $TAREA --reason "Prueba de autorecuperacion"
```
📸 **Captura 12:** grupo de logs con las peticiones (`GET /api/productos ... 200`).
📸 **Captura 13:** lista de alarmas de CloudWatch y el correo de la alarma de prueba.
📸 **Captura 14:** dashboard `mi-tienda-dev`.
📸 **Captura 15:** ECS reemplazando la tarea detenida, con el servicio volviendo a 2/2.
📸 **Captura 16:** presupuesto creado en *Billing → Budgets*.

### Paso 7 – Limpieza (el mismo día)
El orden importa: un bucket con archivos no se puede borrar, y la VPC no se borra mientras tenga recursos dentro.
```bash
aws s3 rm s3://$FRONT --recursive
aws cloudformation delete-stack --stack-name $PROYECTO-dev
aws cloudformation wait stack-delete-complete --stack-name $PROYECTO-dev
aws cloudformation delete-stack --stack-name $PROYECTO-ecr       # EmptyOnDelete borra las imágenes

# Grupos de logs que crean AWS automáticamente (no son parte del stack)
aws logs delete-log-group --log-group-name /aws/rds/instance/$PROYECTO-dev-db/postgresql
aws logs delete-log-group --log-group-name /aws/ecs/containerinsights/$PROYECTO-dev-cluster/performance
```
- Si el borrado falla por el **bucket de imágenes**, vacíalo desde la consola (*Vaciar*, incluye las versiones) y vuelve a borrar el stack.
- Revisa en **AWS Resource Explorer** y en **Facturación** que no haya quedado nada encendido.
- Elimina la **clave de acceso** del usuario administrador y, si quieres, el repositorio de GitHub o sus variables.

📸 **Captura 17:** stacks en `DELETE_COMPLETE` y Resource Explorer sin recursos del proyecto.

---

## 5. Costos de la práctica

Precios aproximados para us-east-2 (pueden variar, y la capa gratuita puede cubrir RDS y el ALB):

| Recurso | ≈ USD/hora |
|---|---|
| NAT Gateway | 0.045 (+0.045 por GB) |
| Application Load Balancer | 0.023 (+ LCU) |
| RDS db.t4g.micro | 0.016 |
| 2 tareas Fargate (0.25 vCPU / 0.5 GB) | 0.025 |
| IPv4 públicas (NAT + ALB) | 0.015 |
| **Total aproximado** | **≈ 0.13–0.15** |

Una tarde de trabajo (4–6 horas) cuesta menos de 1 USD. **Si se olvida encendido, son unos 100 USD al mes.** Por eso el paso 7 es parte del laboratorio.

## 6. Cambios respecto al Parcial 1 y limitaciones

**Cambios (justificados):**
1. **Base de datos: de contenedor a Amazon RDS.** El Parcial 2 exige una base de datos gestionada, y el propio Parcial 1 recomendaba migrar a RDS como mejora futura, porque el contenedor no tenía réplica ni respaldos gestionados.
2. **El balanceador ahora está en la plantilla.** En el Parcial 1 se creaba desde el asistente de ECS; ahora es infraestructura como código, igual que el resto.
3. **Secrets Manager** para la contraseña de la base de datos, en vez de tenerla en un archivo `.env`.

**Limitaciones conocidas (se dicen antes de que las pregunten):**
- **No se implementó el worker de correos** del Parcial 1 (RF5). El backend registra las órdenes, pero el envío de correos quedaría para SES/SQS en una siguiente fase.
- **El registro de usuarios con JWT (RF1) y la protección del panel de administración** no están implementados: el formulario de productos es público. En producción las rutas `POST` irían detrás de autenticación (por ejemplo, Amazon Cognito).
- **Solo HTTP**: sin certificado (ACM) ni CDN (CloudFront), igual que lo advertía el Parcial 1.
- **Un solo NAT Gateway** (en la AZ-a) y **RDS sin Multi-AZ**, para reducir costos. En producción se usaría un NAT por zona y `MultiAZ: true`.
- **Deriva del stack:** cada despliegue del pipeline registra una revisión nueva de la definición de tarea. Si luego se vuelve a ejecutar `cloudformation deploy`, hay que pasar en `ImageTag` la última etiqueta desplegada para no volver a la `v1`.

## 7. Preguntas probables del profesor

- **¿Por qué los contenedores no tienen IP pública?** Porque solo deben recibir tráfico del ALB. Salen a Internet por el NAT, pero nadie puede iniciar una conexión hacia ellos.
- **¿Dónde está la contraseña de la base de datos?** En Secrets Manager, generada por RDS. ECS la inyecta al arrancar la tarea con el rol de ejecución, que solo tiene permiso sobre ese secreto.
- **¿Qué pasa si se cae una zona de disponibilidad?** Hay una tarea en cada zona y el ALB está en las dos, así que la app sigue respondiendo. Lo que no tolera la caída es RDS (sin Multi-AZ) y el NAT (uno solo): son las dos mejoras de producción.
- **¿Cómo se actualiza la app sin caída?** Con rolling update: ECS crea las tareas nuevas, el ALB las prueba con `/health` y solo entonces se drenan las viejas. Si fallan, el circuit breaker hace rollback.
- **¿Cómo entra GitHub a AWS sin claves?** Con OIDC: GitHub entrega un token firmado y AWS lo cambia por credenciales temporales solo si viene de la rama `main` de este repositorio.
- **¿Por qué `/health` no consulta la base de datos?** Para que una falla de RDS no haga que el ALB reinicie contenedores sanos en cadena. La falla de la base la reportan `/db` y las alarmas.
