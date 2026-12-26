# GLISH Sports

1. Sube el proyecto a la rama principal de un repositorio público de GitHub, incluida la carpeta `.github`. Permite que Actions escriba en esa rama.
2. En **Settings → Pages → Build and deployment → Source**, elige **GitHub Actions**. En **Actions → Actualizar GLISH Sports → Run workflow**, ejecuta la rama principal.
3. En TV Bro abre `https://USUARIO.github.io/REPOSITORIO/data/live_status.json`. Es solo el JSON del backend. Se actualiza cada 30 minutos, sujeto a demoras de GitHub.
4. Desde el navegador del celular abre **sources.json → ✏️**, sustituye la URL de prueba entre comillas y pulsa **Commit changes → Commit directly to the default branch → Commit changes**. Usa `"enabled":false` para desactivar. Editar este archivo activa otra consulta.

Para probar localmente usa `python scripts/update_hub.py` con Python 3.12, sin instalar paquetes.
