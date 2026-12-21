#!/usr/bin/env python3
"""Generate the sample PCFs (HOS-80A, HOR-80A) from their CAESAR II listings.

The sources are section 5 of the two reports in "STRESS해석 샘플"
("INPUT LISTING 3 PIPE DATA"), kept as extracted text in .cloud-attachments.
Element directions, bend radii, rigid (valve) weights, restraint gaps and the
nozzle node are read from the listing, so the samples are regenerated from the
reports instead of being hand-typed copies.

    python tools/generate_samples.py                 # both samples
    python tools/generate_samples.py --line HOR-80A  # one of them
    python tools/generate_samples.py --listing x.txt --out y.pcf --name L-1

Modelling conventions, none of which the listing states directly:
  * The route starts at the #N3 nozzle (node 100); the 12" vessel chain
    (nodes 10-80) is equipment, so it is not part of the isometric.  Its anchor
    restraint (node 10, ANC) is emitted as the N3-NOZZLE anchor at the origin.
  * The listing has Y up (Z AXIS UP= NO); PCF draws Z up, so listing (x, y, z)
    becomes PCF (x, z, y).
  * A RIGID with a weight is a valve body in the isometric, emitted as VALVE
    with its WEIGHT, which the engine now carries as a component load.
  * The reducer (150-160) is emitted as plain pipe: the listing gives its two
    diameters but no weight, and the bore change is carried by the smaller pipe
    that follows it.
  * A restraint's free travel (listing 'Z Gap= 3.000 mm') and friction
    coefficient (listing '+Y Mu = .30') go out as GAP / MU attributes, so the
    engine models the gap contacts and the sliding resistance.
  * The listing's Insul Thk (100 mm on this line) is not a PCF field: enter it
    in 보온 두께 of the desktop so the insulation weight is carried.
  * Headers such as PIPING-SPEC A1 and the 1.0/0.98 MPa design/operating
    pressures are isometric datasheet values that the listing does not hold, so
    they stay fixed in header().
"""
import argparse
import math
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ATTACH = os.path.join(ROOT, ".cloud-attachments")
SAMPLES = os.path.join(ROOT, "stress", "samples")

# The report text extracts.  Both lines are 80A process pipe off the same
# 12" vessel; the bore follows the file name (80A = 88.900 mm OD, 5.486 wall).
SOURCES = {
    "HOS-80A": {"listing": "0d004f2b6bba9924abd671985d77e1db931549bfa4acd45fbd3b16a9559b7c23.txt",
                "out": "HOS-80A.pcf", "bore": "80", "anchor": "N3-NOZZLE"},
    "HOR-80A": {"listing": "deb2ecbc49afc8d1815ddbb2607db19b7f28b384e00aa4522b3e8b140c721d8a.txt",
                "out": "HOR-80A.pcf", "bore": "80", "anchor": "N3-NOZZLE"},
}

ELEMENT = re.compile(r'From (\d+) To (\d+) D([XYZ])= (-?[\d,]+(?:\.\d+)?) mm')
RADIUS = re.compile(r'BEND at "(\w+)" end Radius= ([\d,]+(?:\.\d+)?) mm')
BEND_ANGLE = re.compile(r'Bend Angle= ([\d,]+(?:\.\d+)?)')
WEIGHT = re.compile(r'RIGID Weight= ([\d,]+(?:\.\d+)?) kgf')
RESTRAINT = re.compile(
    r'Node (\d+) (ANC|\+?[XYZ])(?: (Gap= [\d,]+(?:\.\d+)? mm))?'
    r'(?: (Mu = [\d.]+))?')
NOZZLE = re.compile(r'Nozzle Node = (\d+)')
# Page headers and footers repeat inside the extracted text.
PAGE_NOISE = re.compile(
    r'CAESAR II 2018.*?P&S ENGINEERING|INPUT LISTING \d+')


def num(text):
    return float(text.replace(',', ''))


def parse_listing(path):
    """Return the elements (with their restraints) and the nozzle node."""
    with open(path, encoding='utf-8') as fp:
        text = fp.read()
    text = text[text.index('PIPE DATA'):text.index('UNITS USED')]
    text = PAGE_NOISE.sub(' ', text)

    found = list(ELEMENT.finditer(text))
    if not found:
        raise SystemExit('no elements found in %s' % path)

    elements = []
    for i, match in enumerate(found):
        chunk = text[match.end():
                     found[i + 1].start() if i + 1 < len(found) else len(text)]
        delta = [0.0, 0.0, 0.0]
        delta['XYZ'.index(match.group(3))] = num(match.group(4))

        radius = angle = None
        bend = RADIUS.search(chunk)
        if bend:
            if bend.group(1) != 'TO':
                raise SystemExit('bend at the FROM end of node %s is not '
                                 'supported' % match.group(1))
            radius = num(bend.group(2))
            angle = num(BEND_ANGLE.search(chunk).group(1))

        weight = WEIGHT.search(chunk)
        restraints = []
        header = chunk.find('RESTRAINTS')
        if header >= 0:
            for node, spec, gap, mu in RESTRAINT.findall(chunk[header:]):
                restraints.append({
                    'node': int(node), 'spec': spec,
                    'gap': num(gap.split('= ')[1].replace(' mm', '')) if gap else 0.0,
                    'mu': float(mu.split('= ')[1]) if mu else 0.0,
                })

        elements.append({
            'from': int(match.group(1)), 'to': int(match.group(2)),
            'delta': delta, 'radius': radius, 'angle': angle,
            'weight': num(weight.group(1)) if weight else 0.0,
            'restraints': restraints,
        })

    start = NOZZLE.search(text)
    start = int(start.group(1)) if start else elements[0]['from']
    return elements, start


def build_route(elements, start):
    """Walk the elements from the nozzle node to the far end of the line."""
    by_from = {}
    for element in elements:
        by_from.setdefault(element['from'], element)
    route, node = [], start
    while node in by_from:
        step = by_from.pop(node)
        route.append(step)
        node = step['to']
    return route


def unit(vector):
    length = math.sqrt(sum(value * value for value in vector))
    return tuple(value / length for value in vector)


def add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def scale(vector, factor):
    return tuple(value * factor for value in vector)


def fmt(vector):
    return '%.2f %.2f %.2f' % tuple(round(value, 2) + 0.0 for value in vector)


def to_pcf(point):
    """Listing (x, y, z) with Y up -> PCF (x, z, y) with Z up."""
    return (point[0], point[2], point[1])


def header(reference):
    return f"""ISOGEN-FILES ISOGEN.FLS
UNITS-BORE MM
UNITS-CO-ORDS MM
UNITS-WEIGHT KGS
PIPELINE-REFERENCE {reference}
    PROJECT-IDENTIFIER {reference}
    PIPING-SPEC A1
    DESIGN-PRESSURE 1.0 MPa
    OPERATING-PRESSURE 0.98 MPa
    DESIGN-TEMPERATURE 300 C
    OPERATING-TEMPERATURE 250 C"""


def pipe(start, end, bore):
    return ['PIPE',
            '    END-POINT %s %s BW' % (fmt(to_pcf(start)), bore),
            '    END-POINT %s %s BW' % (fmt(to_pcf(end)), bore),
            '    SKEY PIPE']


def valve(start, end, weight, bore):
    return ['VALVE',
            '    END-POINT %s %s BW' % (fmt(to_pcf(start)), bore),
            '    END-POINT %s %s BW' % (fmt(to_pcf(end)), bore),
            '    WEIGHT %.2f' % weight,
            '    SKEY VALV']


def elbow(start, centre, end, radius, angle, bore):
    return ['ELBOW',
            '    END-POINT %s %s BW' % (fmt(to_pcf(start)), bore),
            '    CENTRE-POINT %s %s' % (fmt(to_pcf(centre)), bore),
            '    END-POINT %s %s BW' % (fmt(to_pcf(end)), bore),
            '    BEND-RADIUS %.2f' % radius,
            '    ANGLE %d' % round(angle * 100),
            '    SKEY ELBW']


def support(point, key, bore, direction=None, name=None, gap=0.0, mu=0.0):
    lines = ['SUPPORT', '    CO-ORDS %s %s' % (fmt(to_pcf(point)), bore),
             '    SKEY %s' % key]
    if direction:
        lines.append('    SUPPORT-DIRECTION %s' % direction)
    if name:
        lines.append('    NAME %s' % name)
    if gap:
        lines.append('    GAP %.3f' % gap)
    if mu:
        lines.append('    MU %.3f' % mu)
    return lines


def emit(route, start, restraints, bore, anchor_name):
    """Return the PCF body lines for the routed elements and restraints."""
    position = {start: (0.0, 0.0, 0.0)}
    for element in route:
        position[element['to']] = add(position[element['from']],
                                     element['delta'])

    lines = []
    end = position[start]
    for i, element in enumerate(route):
        corner = position[element['to']]
        if element['radius'] is None:
            if element['weight'] > 0.0:
                lines += valve(end, corner, element['weight'], bore)
            else:
                lines += pipe(end, corner, bore)
            end = corner
            continue

        # Split the element at its bend: straight run to the tangent point,
        # the bend itself, then the next element starts at the far tangent.
        if i + 1 == len(route):
            raise SystemExit('the last element of the route has a bend')
        radius = element['radius']
        incoming = unit(element['delta'])
        outgoing = unit(route[i + 1]['delta'])
        tangent_in = sub(corner, scale(incoming, radius))
        tangent_out = add(corner, scale(outgoing, radius))
        halfway = math.radians(element['angle']) / 2.0
        centre = add(corner, scale(sub(outgoing, incoming),
                                  radius * (1.0 - math.cos(halfway))))
        lines += pipe(end, tangent_in, bore)
        lines += elbow(tangent_in, centre, tangent_out, radius,
                       element['angle'], bore)
        end = tangent_out

    # Restraints in listing order, then the anchors that close the isometric.
    anchors = []
    for item in restraints:
        node, spec = item['node'], item['spec']
        if spec == 'ANC':
            # The vessel anchor (node 10) is off the routed pipe, so it sits on
            # the nozzle that starts the isometric.
            anchors.append(support(position.get(node, position[start]), 'ANCH',
                                   bore, name=anchor_name))
            continue
        if node not in position:
            continue
        if spec.endswith('Y'):          # +Y: vertical, with friction if given
            lines += support(position[node], 'SHOE', bore, name=spec,
                             mu=item['mu'])
            continue
        axis = spec[-1]                 # X / Z: horizontal guide, with gap
        lines += support(position[node], 'GUID', bore,
                         direction={'X': 'X', 'Y': 'Z', 'Z': 'Y'}[axis],
                         name=('%s Gap%.3f' % (axis, item['gap'])
                               if item['gap'] else axis),
                         gap=item['gap'])
    for anchor in anchors:
        lines += anchor
    return lines


def generate(listing, out, reference, bore, anchor_name):
    elements, start = parse_listing(listing)
    route = build_route(elements, start)
    restraints = [item for element in elements
                  for item in element['restraints']]
    body = emit(route, start, restraints, bore, anchor_name)
    lines = header(reference).splitlines() + body
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, 'w', encoding='utf-8', newline='') as fp:
        fp.write('\r\n'.join(lines) + '\r\n')
    print('wrote %s: %d elements, %d supports, %d lines' % (
        out, len(route), sum(line == 'SUPPORT' for line in lines), len(lines)))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--line', action='append', choices=sorted(SOURCES),
                        help='sample to regenerate (default: every sample)')
    parser.add_argument('--listing',
                        help='CAESAR II report text for a one-off sample')
    parser.add_argument('--out', help='output PCF for --listing')
    parser.add_argument('--name', help='line reference for --listing')
    parser.add_argument('--bore', default='80', help='PCF bore in mm')
    args = parser.parse_args(argv)

    if args.listing:
        if not (args.out and args.name):
            raise SystemExit('--listing needs --out and --name')
        generate(args.listing, args.out, args.name, args.bore, args.name)
        return

    for name in args.line or list(SOURCES):
        spec = SOURCES[name]
        generate(os.path.join(ATTACH, spec['listing']),
                 os.path.join(SAMPLES, spec['out']),
                 name, spec['bore'], spec['anchor'])


if __name__ == '__main__':
    main()
