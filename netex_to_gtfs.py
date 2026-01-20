import xml.etree.ElementTree as ET
import csv
import os
import argparse
import shutil
from datetime import datetime, timedelta
import sys

# Namespaces
NS = {
    'netex': 'http://www.netex.org.uk/netex',
    'gml': 'http://www.opengis.net/gml/3.2'
}

def strip_ns(tag):
    return tag.split('}')[-1]

class ProgressBar:
    def __init__(self, total=None, desc="Processing", unit="items"):
        self.total = total
        self.current = 0
        self.desc = desc
        self.unit = unit
        self.last_update = 0
        
    def update(self, n=1):
        self.current += n
        # Update every 1000 items or if completed to avoid slowing down too much
        if self.current - self.last_update >= 1000 or (self.total and self.current >= self.total):
            self._print()
            self.last_update = self.current
        
    def _print(self):
        if self.total:
            percent = 100 * self.current / self.total
            bar_length = 30
            filled_length = int(bar_length * self.current // self.total)
            bar = '=' * filled_length + '-' * (bar_length - filled_length)
            sys.stdout.write(f'\r{self.desc}: [{bar}] {percent:.1f}% ({self.current}/{self.total})')
        else:
            sys.stdout.write(f'\r{self.desc}: {self.current} {self.unit}')
        sys.stdout.flush()
        
    def close(self):
        self._print()
        sys.stdout.write('\n')

class NetexToGtfsConverter:
    def __init__(self):
        self.agencies = {}
        self.stops = {}
        self.routes = {}
        self.calendar_dates = set() # (service_id, date, exception_type)
        self.trips = {} # trip_id -> trip dict
        self.stop_times = {} # trip_id -> list of stop times
        self.shapes = [] # List of dicts for shapes.txt
        
        # Helper mappings
        self.stop_point_map = {} # StopPointInJourneyPattern ID -> ScheduledStopPoint ID
        self.day_type_map = {} # DayType ID -> Service ID (we'll use DayType ID as service_id)
        self.operating_periods = {} # OperatingPeriod ID -> {start, end, bits}
        self.day_type_assignment = {} # DayType ID -> OperatingPeriod ID
        
        self.service_links = {} # Link ID -> [(lat, lon), ...]
        self.patterns = {} # Pattern ID -> [Link ID, ...]
        self.pattern_line_map = {} # Pattern ID -> LineRef for trips missing direct line
        self.trip_pattern_map = {} # Trip ID -> Pattern ID
        
    def parse_file(self, file_path):
        print(f"Parsing {file_path}...")
        file_size = os.path.getsize(file_path)
        pb = ProgressBar(desc="  Parsing XML", unit="elems")
        
        context = ET.iterparse(file_path, events=('end',))
        
        for event, elem in context:
            pb.update()
            tag = strip_ns(elem.tag)
            
            if tag == 'Operator':
                self.parse_agency(elem)
            elif tag == 'ScheduledStopPoint':
                self.parse_stop(elem)
            elif tag == 'Line':
                self.parse_route(elem)
            elif tag == 'UicOperatingPeriod':
                self.parse_operating_period(elem)
            elif tag == 'DayTypeAssignment':
                self.parse_day_type_assignment(elem)
            elif tag == 'StopPointInJourneyPattern':
                self.parse_stop_point_link(elem)
            elif tag == 'ServiceJourney':
                self.parse_trip(elem)
            elif tag == 'ServiceLink':
                self.parse_service_link(elem)
            elif tag == 'ServiceJourneyPattern':
                self.parse_service_journey_pattern(elem)
            
            # Clear element to save memory
            if tag in ['ServiceJourney', 'ScheduledStopPoint', 'Line', 'Operator', 'UicOperatingPeriod', 
                       'DayTypeAssignment', 'ServiceLink', 'ServiceJourneyPattern']:
                elem.clear()
        
        pb.close()

    def parse_agency(self, elem):
        agency_id = elem.get('id')
        name = elem.find('netex:Name', NS).text
        
        # Try to find phone and url
        phone = ""
        url = ""
        contact = elem.find('netex:ContactDetails', NS)
        if contact is not None:
            p = contact.find('netex:Phone', NS)
            if p is not None: phone = p.text
            u = contact.find('netex:Url', NS)
            if u is not None: url = u.text
            
        self.agencies[agency_id] = {
            'agency_id': agency_id,
            'agency_name': name,
            'agency_url': url if url else "http://example.com",
            'agency_timezone': 'Europe/Rome',
            'agency_phone': phone,
            'agency_lang': 'it'
        }

    def parse_stop(self, elem):
        stop_id = elem.get('id')
        name = elem.find('netex:Name', NS).text
        
        lat = ""
        lon = ""
        location = elem.find('netex:Location', NS)
        if location is not None:
            lat = location.find('netex:Latitude', NS).text
            lon = location.find('netex:Longitude', NS).text
            
        self.stops[stop_id] = {
            'stop_id': stop_id,
            'stop_name': name,
            'stop_lat': lat,
            'stop_lon': lon,
            'location_type': 0
        }

    def parse_route(self, elem):
        route_id = elem.get('id')
        name = elem.find('netex:Name', NS).text
        short_name = elem.find('netex:ShortName', NS)
        short_name = short_name.text if short_name is not None else ""
        
        op_ref = elem.find('netex:OperatorRef', NS)
        agency_id = op_ref.get('ref') if op_ref is not None else ""
        
        transport_mode = elem.find('netex:TransportMode', NS).text
        route_type = 2 
        if transport_mode == 'bus': route_type = 3
        elif transport_mode == 'tram': route_type = 0
        elif transport_mode == 'underground': route_type = 1
        
        self.routes[route_id] = {
            'route_id': route_id,
            'agency_id': agency_id,
            'route_short_name': short_name,
            'route_long_name': name,
            'route_type': route_type
        }

    def parse_operating_period(self, elem):
        op_id = elem.get('id')
        from_date = elem.find('netex:FromDate', NS).text
        to_date = elem.find('netex:ToDate', NS).text
        bits = elem.find('netex:ValidDayBits', NS)
        bits = bits.text if bits is not None else ""
        
        self.operating_periods[op_id] = {
            'from_date': from_date,
            'to_date': to_date,
            'bits': bits
        }

    def parse_day_type_assignment(self, elem):
        op_ref = elem.find('netex:OperatingPeriodRef', NS)
        dt_ref = elem.find('netex:DayTypeRef', NS)
        
        if op_ref is not None and dt_ref is not None:
            self.day_type_assignment[dt_ref.get('ref')] = op_ref.get('ref')

    def parse_stop_point_link(self, elem):
        # Link StopPointInJourneyPattern to ScheduledStopPoint
        sp_id = elem.get('id')
        ssp_ref = elem.find('netex:ScheduledStopPointRef', NS)
        if ssp_ref is not None:
            self.stop_point_map[sp_id] = ssp_ref.get('ref')

    def parse_service_link(self, elem):
        link_id = elem.get('id')
        line_string = elem.find('.//gml:LineString', NS)
        if line_string is not None:
            pos_list = line_string.find('gml:posList', NS)
            if pos_list is not None and pos_list.text:
                coords = pos_list.text.strip().split()
                # Format: lon lat lon lat ...
                points = []
                for i in range(0, len(coords), 2):
                    if i+1 < len(coords):
                        points.append((coords[i+1], coords[i])) # lat, lon
                self.service_links[link_id] = points

    def parse_service_journey_pattern(self, elem):
        pattern_id = elem.get('id')
        links = []
        # Capture the line reference so trips can inherit it if missing
        line_ref = None
        route_view = elem.find('netex:RouteView', NS)
        if route_view is not None:
            lr = route_view.find('netex:LineRef', NS)
            if lr is not None:
                line_ref = lr.get('ref')

        points_in_seq = elem.find('netex:pointsInSequence', NS)
        if points_in_seq is not None:
            for sp in points_in_seq.findall('netex:StopPointInJourneyPattern', NS):
                link_ref = sp.find('netex:OnwardServiceLinkRef', NS)
                if link_ref is not None:
                    links.append(link_ref.get('ref'))
        self.patterns[pattern_id] = links
        if line_ref:
            self.pattern_line_map[pattern_id] = line_ref

    def parse_trip(self, elem):
        trip_id = elem.get('id')
        
        # Route Ref
        line_ref = None
        flex_line = elem.find('netex:FlexibleLineView', NS)
        if flex_line is not None:
            lr = flex_line.find('netex:LineRef', NS)
            if lr is not None: line_ref = lr.get('ref')
        
        if not line_ref:
            # Try direct child
            lr = elem.find('netex:LineRef', NS)
            if lr is not None: line_ref = lr.get('ref')
            
        # Service ID (DayType)
        service_id = None
        day_types = elem.find('netex:dayTypes', NS)
        if day_types is not None:
            dt_ref = day_types.find('netex:DayTypeRef', NS)
            if dt_ref is not None: service_id = dt_ref.get('ref')
            
        # Pattern Ref
        pattern_ref = elem.find('netex:ServiceJourneyPatternRef', NS)
        pattern_id = pattern_ref.get('ref') if pattern_ref is not None else ""

        # Fallback: if no LineRef on the journey, inherit from the pattern
        if not line_ref and pattern_id in self.pattern_line_map:
            line_ref = self.pattern_line_map[pattern_id]
        
        # Headsign
        headsign = ""
        name = elem.find('netex:Name', NS)
        if name is not None: headsign = name.text
        
        if line_ref and service_id:
            self.trips[trip_id] = {
                'route_id': line_ref,
                'service_id': service_id,
                'trip_id': trip_id,
                'trip_headsign': headsign,
                'shape_id': pattern_id # Use pattern_id as shape_id
            }
            
            if pattern_id:
                self.trip_pattern_map[trip_id] = pattern_id
            
            # Stop Times
            passing_times = elem.find('netex:passingTimes', NS)
            if passing_times is not None:
                seq = 1
                current_trip_stop_times = []
                last_time_seconds = -1
                
                for pt in passing_times.findall('netex:TimetabledPassingTime', NS):
                    sp_ref = pt.find('netex:StopPointInJourneyPatternRef', NS)
                    if sp_ref is not None:
                        sp_id = sp_ref.get('ref')
                        stop_id = self.stop_point_map.get(sp_id)
                        
                        arr_time = pt.find('netex:ArrivalTime', NS)
                        dep_time = pt.find('netex:DepartureTime', NS)
                        
                        # Handle missing times (in some feeds only one is present)
                        arr_val = arr_time.text if arr_time is not None else (dep_time.text if dep_time is not None else "")
                        dep_val = dep_time.text if dep_time is not None else (arr_time.text if arr_time is not None else "")
                        
                        # Normalize times (handle midnight crossing)
                        def time_to_seconds(t_str):
                            if not t_str: return 0
                            parts = t_str.split(':')
                            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2].split('.')[0])

                        def seconds_to_time(seconds):
                            h = seconds // 3600
                            m = (seconds % 3600) // 60
                            s = seconds % 60
                            return f"{h:02d}:{m:02d}:{s:02d}"

                        if arr_val and dep_val:
                            arr_sec = time_to_seconds(arr_val)
                            dep_sec = time_to_seconds(dep_val)
                            
                            # Ensure monotonicity for arrival relative to previous departure
                            if last_time_seconds != -1:
                                while arr_sec < last_time_seconds:
                                    arr_sec += 86400
                            
                            # Ensure departure is after arrival
                            while dep_sec < arr_sec:
                                dep_sec += 86400
                                    
                            last_time_seconds = dep_sec
                            
                            arr_val = seconds_to_time(arr_sec)
                            dep_val = seconds_to_time(dep_sec)

                        if stop_id:
                            current_trip_stop_times.append({
                                'trip_id': trip_id,
                                'arrival_time': arr_val,
                                'departure_time': dep_val,
                                'stop_id': stop_id,
                                'stop_sequence': seq
                            })
                            seq += 1
                
                self.stop_times[trip_id] = current_trip_stop_times

    def filter_trips(self):
        print("Filtering trips...")
        valid_service_ids = set()
        for service_id, date, exception_type in self.calendar_dates:
            valid_service_ids.add(service_id)
            
        # Filter trips
        valid_trips = {}
        for trip_id, trip in self.trips.items():
            if trip['service_id'] in valid_service_ids:
                valid_trips[trip_id] = trip
        
        print(f"  Kept {len(valid_trips)} trips out of {len(self.trips)}")
        self.trips = valid_trips
        
        # Filter stop_times
        valid_stop_times = {}
        for trip_id, stop_times in self.stop_times.items():
            if trip_id in self.trips:
                valid_stop_times[trip_id] = stop_times
        self.stop_times = valid_stop_times

    def process_calendars(self):
        print("Processing calendars...")
        pb = ProgressBar(total=len(self.day_type_assignment), desc="  Generating dates")
        # Generate calendar_dates.txt
        for day_type_id, op_id in self.day_type_assignment.items():
            pb.update()
            if op_id in self.operating_periods:
                op = self.operating_periods[op_id]
                start_date_str = op['from_date'].split('T')[0]
                bits = op['bits']
                
                start_date = datetime.strptime(start_date_str, "%Y-%m-%d")
                
                for i, bit in enumerate(bits):
                    if bit == '1':
                        current_date = start_date + timedelta(days=i)
                        date_str = current_date.strftime("%Y%m%d")
                        self.calendar_dates.add((day_type_id, date_str, 1))
        pb.close()

    def process_shapes(self):
        print("Processing shapes...")
        processed_patterns = set()
        
        # Only process patterns that are actually used by trips
        used_patterns = set()
        for trip in self.trips.values():
             if trip['trip_id'] in self.trip_pattern_map:
                 used_patterns.add(self.trip_pattern_map[trip['trip_id']])

        pb = ProgressBar(total=len(used_patterns), desc="  Generating shapes")
        
        for pattern_id in used_patterns:
            pb.update()
            if pattern_id in self.patterns and pattern_id not in processed_patterns:
                links = self.patterns[pattern_id]
                seq = 1
                for link_id in links:
                    if link_id in self.service_links:
                        points = self.service_links[link_id]
                        for lat, lon in points:
                            self.shapes.append({
                                'shape_id': pattern_id,
                                'shape_pt_lat': lat,
                                'shape_pt_lon': lon,
                                'shape_pt_sequence': seq
                            })
                            seq += 1
                processed_patterns.add(pattern_id)
        pb.close()

    def write_gtfs(self, output_dir):
        if not os.path.exists(output_dir):
            os.makedirs(output_dir)
            
        print(f"Writing GTFS to {output_dir}...")
        
        # agency.txt
        with open(os.path.join(output_dir, 'agency.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['agency_id', 'agency_name', 'agency_url', 'agency_timezone', 'agency_phone', 'agency_lang'])
            writer.writeheader()
            for a in self.agencies.values():
                writer.writerow(a)

        # feed_info.txt
        with open(os.path.join(output_dir, 'feed_info.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['feed_publisher_name', 'feed_publisher_url', 'feed_lang'])
            writer.writeheader()
            writer.writerow({
                'feed_publisher_name': 'NeTEx Converter',
                'feed_publisher_url': 'http://example.com',
                'feed_lang': 'it'
            })
                
        # stops.txt
        # Filter stops to only include those used in stop_times
        used_stop_ids = set()
        for stop_times in self.stop_times.values():
            for st in stop_times:
                used_stop_ids.add(st['stop_id'])

        with open(os.path.join(output_dir, 'stops.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['stop_id', 'stop_name', 'stop_lat', 'stop_lon', 'location_type'])
            writer.writeheader()
            for s in self.stops.values():
                if s['stop_id'] in used_stop_ids:
                    writer.writerow(s)
                
        # routes.txt
        with open(os.path.join(output_dir, 'routes.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['route_id', 'agency_id', 'route_short_name', 'route_long_name', 'route_type'])
            writer.writeheader()
            for r in self.routes.values():
                writer.writerow(r)
                
        # calendar_dates.txt
        with open(os.path.join(output_dir, 'calendar_dates.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(['service_id', 'date', 'exception_type'])
            for cd in self.calendar_dates:
                writer.writerow(cd)
                
        # trips.txt
        with open(os.path.join(output_dir, 'trips.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['route_id', 'service_id', 'trip_id', 'trip_headsign', 'shape_id'])
            writer.writeheader()
            for t in self.trips.values():
                writer.writerow(t)
                
        # stop_times.txt
        with open(os.path.join(output_dir, 'stop_times.txt'), 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['trip_id', 'arrival_time', 'departure_time', 'stop_id', 'stop_sequence'])
            writer.writeheader()
            for trip_id, stop_times in self.stop_times.items():
                for st in stop_times:
                    # Format times to HH:MM:SS
                    if len(st['arrival_time']) == 5: st['arrival_time'] += ":00"
                    if len(st['departure_time']) == 5: st['departure_time'] += ":00"
                    writer.writerow(st)
                
        # shapes.txt
        if self.shapes:
            with open(os.path.join(output_dir, 'shapes.txt'), 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=['shape_id', 'shape_pt_lat', 'shape_pt_lon', 'shape_pt_sequence'])
                writer.writeheader()
                for s in self.shapes:
                    writer.writerow(s)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Convert NeTEx to GTFS.')
    parser.add_argument('--netexlvl1', required=True, help='Path to Level 1 NeTEx XML file')
    parser.add_argument('--netexlvl2', required=False, help='Path to Level 2 NeTEx XML file')
    parser.add_argument('--output', dest='output_dir', default='gtfs_output',
                        help='Output directory for GTFS files')
    parser.add_argument('--zip', action='store_true', help='Zip the output directory')

    args = parser.parse_args()

    converter = NetexToGtfsConverter()
    
    # Process Level 1
    if os.path.exists(args.netexlvl1):
        converter.parse_file(args.netexlvl1)
    else:
        print(f"Error: File {args.netexlvl1} not found.")
        sys.exit(1)

    # Process Level 2
    if args.netexlvl2:
        if os.path.exists(args.netexlvl2):
            converter.parse_file(args.netexlvl2)
        else:
            print(f"Error: File {args.netexlvl2} not found.")
            sys.exit(1)
        
    converter.process_calendars()
    converter.filter_trips()
    converter.process_shapes()
    converter.write_gtfs(args.output_dir)
    
    if args.zip:
        zip_filename = f"{args.output_dir}.zip"
        print(f"Zipping output to {zip_filename}...")
        shutil.make_archive(args.output_dir, 'zip', args.output_dir)
        print(f"Created {zip_filename}")

    print("Conversion complete!")

