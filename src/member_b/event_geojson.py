"""将真实格点单元并成GeoJSON；保留孔洞，不做平滑或膨胀。"""
import json
import numpy as np
from shapely import union_all
from shapely.geometry import box, mapping, shape, Point
from shapely.geometry.polygon import orient


def footprint(cells, latitudes, longitudes, step=.5):
    south = np.maximum(latitudes - step/2, -90.)
    north = np.minimum(latitudes + step/2, 90.)
    polygons = [box(float(longitudes[x] - step/2), float(south[y]),
                    float(longitudes[x] + step/2), float(north[y])) for y, x in cells]
    geom = union_all(polygons).normalize()
    if geom.geom_type == 'Polygon':
        geom = orient(geom, sign=1.0)
    elif geom.geom_type == 'MultiPolygon':
        from shapely.geometry import MultiPolygon
        geom = MultiPolygon([orient(g, sign=1.0) for g in geom.geoms])
    else:
        raise ValueError('足迹必须是非空Polygon或MultiPolygon')
    if not geom.is_valid:
        raise ValueError('足迹拓扑无效')
    return geom


def write_objects(path, nodes, labels, ds, context):
    features = []
    for node in nodes:
        cells = np.argwhere(labels[node['t']] == node['node_id'])
        geom = footprint(cells, ds.latitude.values, ds.longitude.values)
        properties = {k: v for k, v in node.items() if k != 'cells'}
        properties.update(context, object_id=node['node_id'], event_id=node.get('event_id'),
                          retained_event=node.get('event_id') is not None,
                          centroid=[node['longitude'], node['latitude']])
        features.append(dict(type='Feature', id=f"{context['run_id']}:node-{node['node_id']}",
                             bbox=list(geom.bounds), geometry=mapping(geom), properties=properties))
    collection = dict(type='FeatureCollection', **context, features=features)
    path.write_text(json.dumps(collection, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    # 从写出的坐标回查所有输入格点中心，确保连孔洞也与标签逐格对应。
    loaded = json.loads(path.read_text(encoding='utf-8'))
    for feature, node in zip(loaded['features'], nodes):
        geom = shape(feature['geometry'])
        actual = np.array([[geom.covers(Point(float(x), float(y))) for x in ds.longitude.values]
                           for y in ds.latitude.values])
        np.testing.assert_array_equal(actual, labels[node['t']] == node['node_id'])
        rows = np.nonzero(labels[node['t']] == node['node_id'])[0]
        lat = ds.latitude.values[rows]
        expected_area = .5 * (np.minimum(lat + .25, 90.) - np.maximum(lat - .25, -90.)).sum()
        np.testing.assert_allclose(geom.area, expected_area)
    return len(features)
