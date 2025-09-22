# app.py - Versión Final con Corrección de 'get_extents'

import ezdxf
import requests
import pyproj
import numpy as np
from skimage import measure
from flask import Flask, request, send_file, render_template
from io import BytesIO, StringIO
import json
from shapely.geometry import LineString, Polygon, MultiPolygon
from shapely.ops import unary_union
import math
from ezdxf.math import Matrix44
from ezdxf import bbox # <-- ¡NUEVA IMPORTACIÓN IMPORTANTE!

# --- CONFIGURACIÓN Y FUNCIONES (SIN CAMBIOS HASTA add_osm_data_to_dxf) ---
app = Flask(__name__)
OVERPASS_URL = "http://overpass-api.de/api/interpreter"
ELEVATION_API_URL = "https://api.open-elevation.com/api/v1/lookup"
CONTOUR_GRID_SIZE = 75

def get_street_width(tags):
    highway_tag = tags.get('highway')
    if not highway_tag: return 0
    if highway_tag in ['motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link']: return 8.0
    if highway_tag in ['unclassified', 'residential', 'living_street', 'service', 'road']: return 8.0
    if highway_tag in ['path', 'track', 'footway', 'cycleway', 'pedestrian', 'steps', 'bridleway']: return 5.0
    return 0

def add_osm_data_to_dxf(doc, msp, bounds, transformer, element_type, key, layer_name, color, is_closed):
    print(f"-> Obteniendo datos de OSM para: {layer_name}")
    doc.layers.new(name=layer_name, dxfattribs={'color': color})
    if layer_name == 'CALLES': doc.layers.new(name="CALLES_TEXTO", dxfattribs={'color': 6})
    query = f"""
    [out:json][timeout:30];
    ( {element_type}["{key}"]({bounds['south']},{bounds['west']},{bounds['north']},{bounds['east']}); );
    (._;>;);
    out;
    """
    response = requests.get(OVERPASS_URL, params={'data': query})
    response.raise_for_status()
    data = response.json()
    nodes = {node['id']: (node['lon'], node['lat']) for node in data.get('elements', []) if node['type'] == 'node'}
    ways = [elem for elem in data.get('elements', []) if elem['type'] == 'way']
    print(f"   - Se encontraron {len(ways)} elementos.")

    if layer_name == 'CALLES':
        all_street_polygons = []
        print("   - Generando polígonos y nombres de calles...")
        for element in ways:
            latlon_points = [nodes[node_id] for node_id in element.get('nodes', []) if node_id in nodes]
            if len(latlon_points) > 1:
                utm_points = [transformer.transform(lon, lat) for lon, lat in latlon_points]
                utm_line = LineString(utm_points)
                tags = element.get('tags', {})
                street_name = tags.get('name')
                
                if street_name:
                    centroid = utm_line.centroid
                    start_point, end_point = utm_line.coords[0], utm_line.coords[-1]
                    angle = math.degrees(math.atan2(end_point[1] - start_point[1], end_point[0] - start_point[0]))

                    msp.add_text(street_name, dxfattribs={
                        'layer': 'CALLES_TEXTO',
                        'insert': (centroid.x, centroid.y),
                        'align_point': (centroid.x, centroid.y),
                        'height': 2.0,
                        'rotation': angle,
                        'halign': 1
                    })

                width = get_street_width(tags)
                if width > 0:
                    polygon = utm_line.buffer(width / 2, cap_style='round', join_style='round')
                    if not polygon.is_valid: polygon = polygon.buffer(0)
                    if not polygon.is_empty and polygon.is_valid: all_street_polygons.append(polygon)

        if not all_street_polygons: print("   - No se encontraron calles válidas."); return
        print(f"   - Unificando {len(all_street_polygons)} polígonos..."); merged_geometry = unary_union(all_street_polygons); print("   - Unificación completada.")
        
        def draw_polygon_with_holes(poly):
            msp.add_lwpolyline(list(poly.exterior.coords), dxfattribs={'layer': layer_name, 'flags': 1})
            for interior in poly.interiors: msp.add_lwpolyline(list(interior.coords), dxfattribs={'layer': layer_name, 'flags': 1})
        if merged_geometry.geom_type == 'Polygon': draw_polygon_with_holes(merged_geometry)
        elif merged_geometry.geom_type == 'MultiPolygon':
            for poly in merged_geometry.geoms: draw_polygon_with_holes(poly)
    
    else: # Lógica para edificios
        for element in ways:
            points = []
            for node_id in element.get('nodes', []):
                if node_id in nodes: lon, lat = nodes[node_id]; x, y = transformer.transform(lon, lat); points.append((x, y))
            if len(points) > 1: msp.add_lwpolyline(points, dxfattribs={'layer': layer_name, 'flags': 1 if is_closed else 0})

def add_contours_to_dxf(doc, msp, bounds, transformer):
    # (Esta función no cambia)
    print("-> Obteniendo datos de elevación para topografía...")
    lats = np.linspace(bounds['south'], bounds['north'], CONTOUR_GRID_SIZE)
    lons = np.linspace(bounds['west'], bounds['east'], CONTOUR_GRID_SIZE)
    grid_lons, grid_lats = np.meshgrid(lons, lats)
    locations = [{"latitude": lat, "longitude": lon} for lat, lon in zip(grid_lats.ravel(), grid_lons.ravel())]
    response = requests.post(ELEVATION_API_URL, json={"locations": locations})
    response.raise_for_status()
    elevation_data = response.json()['results']
    elevations = np.array([item['elevation'] for item in elevation_data]).reshape(CONTOUR_GRID_SIZE, CONTOUR_GRID_SIZE)
    print(f"   - Elevación obtenida. Mín: {elevations.min():.2f}m, Máx: {elevations.max():.2f}m")
    doc.layers.new(name="CURVAS_PRINCIPALES", dxfattribs={'color': 2}); doc.layers.new(name="CURVAS_SECUNDARIAS", dxfattribs={'color': 8})
    min_elev, max_elev = int(np.floor(elevations.min())), int(np.ceil(elevations.max()))
    interval_secundario = 2; interval_principal = 10
    sw_utm = transformer.transform(bounds['west'], bounds['south']); ne_utm = transformer.transform(bounds['east'], bounds['north'])
    for level in range(min_elev, max_elev + 1):
        if level % interval_secundario == 0:
            layer_name = "CURVAS_PRINCIPALES" if level % interval_principal == 0 else "CURVAS_SECUNDARIAS"
            contours = measure.find_contours(elevations, level)
            for contour in contours:
                utm_contour = []
                for point in contour:
                    lon_frac = point[1] / (CONTOUR_GRID_SIZE - 1); lat_frac = point[0] / (CONTOUR_GRID_SIZE - 1)
                    x_utm = sw_utm[0] + (ne_utm[0] - sw_utm[0]) * lon_frac; y_utm = sw_utm[1] + (ne_utm[1] - sw_utm[1]) * lat_frac
                    utm_contour.append((x_utm, y_utm))
                if len(utm_contour) > 1: msp.add_lwpolyline(utm_contour, dxfattribs={'layer': layer_name, 'elevation': level})

@app.route('/')
def index(): return render_template('index.html')

@app.route('/generate_dxf', methods=['POST'])
def generate_dxf_route():
    try:
        data = request.json
        bounds, layers_to_include = data['bounds'], data['layers']
        print(f"\n--- Nueva Solicitud de DXF ---\nLímites: {bounds}\nCapas solicitadas: {layers_to_include}")
        center_lon = (bounds['west'] + bounds['east']) / 2; center_lat = (bounds['south'] + bounds['north']) / 2
        utm_zone = int((center_lon + 180) / 6) + 1
        crs_epsg = f"EPSG:326{utm_zone}" if center_lat >= 0 else f"EPSG:327{utm_zone}"
        transformer = pyproj.Transformer.from_crs("EPSG:4326", crs_epsg, always_xy=True)
        doc = ezdxf.new(); msp = doc.modelspace()
        
        if 'calles' in layers_to_include: add_osm_data_to_dxf(doc, msp, bounds, transformer, 'way', 'highway', 'CALLES', 7, False)
        if 'edificios' in layers_to_include: add_osm_data_to_dxf(doc, msp, bounds, transformer, 'way', 'building', 'EDIFICIOS', 1, True)
        if 'topografia' in layers_to_include: add_contours_to_dxf(doc, msp, bounds, transformer)

        # === INICIO DE LA CORRECCIÓN DE LA FUNCIÓN DE MOVER ===
        # Usamos la herramienta 'bbox.extents' para medir el modelspace
        try:
            extents = bbox.extents(msp)
            if extents.has_extents:
                transform_matrix = Matrix44.translate(-extents.extmin.x, -extents.extmin.y, 0)
                for entity in msp:
                    entity.transform(transform_matrix)
                print(f"   - Dibujo movido al origen para una mejor visualización en AutoCAD.")
        except Exception as e:
            print(f"   - Advertencia: No se pudo mover el dibujo al origen. Error: {e}")
        # === FIN DE LA CORRECCIÓN ===

        string_io = StringIO(); doc.write(string_io)
        dxf_string = string_io.getvalue()
        mem_file = BytesIO(dxf_string.encode('utf-8')); mem_file.seek(0)
        print("--- Proceso completado. Enviando archivo. ---\n")
        return send_file(mem_file, as_attachment=True, download_name='cadmapper_clone_fixed.dxf', mimetype='application/vnd.dxf')
    except Exception as e:
        print(f"!!! ERROR CRÍTICO: {e}")
        return str(e), 500

if __name__ == '__main__': app.run(debug=True)