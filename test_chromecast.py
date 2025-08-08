import pychromecast
import time
import logging
from pychromecast.controllers.youtube import YouTubeController
from pychromecast.discovery import CastBrowser

# Configuración básica de logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def discover_chromecasts():
    """Descubre todos los dispositivos Chromecast en la red."""
    logger.info("Buscando dispositivos Chromecast...")
    browser = CastBrowser()
    casts = browser.discover_chromecasts()
    logger.info(f"Dispositivos encontrados: {[cc.device.friendly_name for cc in casts]}")
    return casts, browser

def cast_to_device(chromecast, media_url, content_type="video/mp4"):
    """Intenta transmitir contenido a un Chromecast específico."""
    try:
        logger.info(f"Conectando a {chromecast.device.friendly_name}...")
        chromecast.wait(timeout=10)
        
        # Preparamos el controlador de medios
        mc = chromecast.media_controller
        logger.info(f"Transmitiendo {media_url} a {chromecast.device.friendly_name}")
        
        # Intentamos reproducir el contenido
        mc.play_media(media_url, content_type)
        mc.block_until_active(timeout=15)
        
        logger.info(f"Reproduciendo en {chromecast.device.friendly_name}")
        return True
        
    except Exception as e:
        logger.error(f"Error al transmitir a {chromecast.device.friendly_name}: {str(e)}")
        return False

def main():
    # URL de prueba (reemplazar por tu contenido)
    TEST_URL = "http://commondatastorage.googleapis.com/gtv-videos-bucket/sample/BigBuckBunny.mp4"
    
    try:
        # Descubrir dispositivos
        chromecasts, browser = discover_chromecasts()
        
        if not chromecasts:
            logger.error("No se encontraron dispositivos Chromecast")
            return
            
        # Seleccionar el primer dispositivo encontrado
        chromecast = chromecasts[0]
        
        # Intentar transmitir contenido de prueba
        if cast_to_device(chromecast, TEST_URL):
            logger.info("Transmisión exitosa!")
            logger.info(f"El contenido se está reproduciendo en {chromecast.device.friendly_name}")
            logger.info("Manten presionada cualquier tecla para detener...")
            input()
            
        # Detener la reproducción antes de salir
        chromecast.quit_app()
        
    except KeyboardInterrupt:
        logger.info("Detenido por el usuario")
    except Exception as e:
        logger.error(f"Error inesperado: {str(e)}")
    finally:
        browser.stop_discovery()  # Detener el descubrimiento
        logger.info("Programa terminado")

if __name__ == "__main__":
    main()
