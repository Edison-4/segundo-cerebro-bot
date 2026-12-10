def guardar_en_drive_pendiente(tipo: str, nombre: str, categoria: str, etiquetas: list) -> str:
    """
    Estructura lista para conectar con Google Drive API.
    Por ahora confirma la clasificación antes de activar las credenciales de Google.
    """
    tags_texto = " ".join(etiquetas) if etiquetas else "Sin etiquetas"
    return (
        f"Clasificado en: {categoria}\n"
        f"Tipo: {tipo}\n"
        f"Elemento: {nombre}\n"
        f"Etiquetas: {tags_texto}\n"
        f"Estado Drive: Listo para vincular API"
    )