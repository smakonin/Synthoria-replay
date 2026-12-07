"""One-way utility conductor run lengths in the synthetic flat-terrain design."""
import math


def wall_to_meter_m(segment, terminal=None):
    """Length after an overhead service attachment, at the same plan coordinates."""
    if segment['layer'] != 'service_drop' or segment.get('installation') != 'overhead':
        return 0.0
    if terminal is None or terminal['id'] != segment['to_node_id']:
        raise ValueError(f"{segment['id']}: residential service requires its meter attachment")
    if not math.isclose(terminal['attachment_height_agl_m'], segment['to_attachment_height_agl_m']):
        raise ValueError(f"{segment['id']}: attachment heights disagree")
    return abs(terminal['attachment_height_agl_m'] - terminal['meter_height_agl_m'])


def electrical_length_m(segment, service_point_properties=None):
    """Plan polyline and AGL attachments, with vertical underground risers or wall lead."""
    horizontal = segment['length_m']
    start = segment['from_attachment_height_agl_m']
    end = segment['to_attachment_height_agl_m']
    if segment.get('installation') == 'underground':
        return horizontal + start + end + 2 * segment['burial_depth_m']
    return math.hypot(horizontal, end - start) + wall_to_meter_m(segment, service_point_properties)


def elevation_profile(segment, terminal=None):
    """[Horizontal chainage, height AGL] knots, in metres along the archived polyline."""
    distance = segment['length_m']
    start, end = segment['from_attachment_height_agl_m'], segment['to_attachment_height_agl_m']
    profile = [[0, start]]
    if segment.get('installation') == 'underground':
        level = -segment['burial_depth_m']
        profile.extend([[0, level], [distance, level]])
    profile.append([distance, end])
    if wall_to_meter_m(segment, terminal):
        profile.append([distance, terminal['meter_height_agl_m']])
    return profile
