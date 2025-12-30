"""
EIT Curricula HTML-to-Spreadsheet Parser

Parses HTML course data from .htm files and uploads them to Google Sheets
organized by Entry/Exit points, with separate tabs per university.
"""

import re
import time
from pathlib import Path
from bs4 import BeautifulSoup
import gspread
from googleapiclient.discovery import build


def extract_path_name(filename: str) -> str:
    """Extract the EIT path name from the filename."""
    # Example: "Entry & Exit - Autonomous Systems and Intelligent Robots __ EIT Digital Master School.htm"
    # We want: "Autonomous Systems and Intelligent Robots"
    match = re.search(r'Entry & Exit - (.+?) __ EIT Digital Master School\.htm', filename)
    if match:
        return match.group(1).strip()
    return filename.replace('.htm', '')


def normalize_semester(semester_text: str, is_entry: bool) -> str:
    """
    Normalize semester information to Semester 1, 2, 3, or 4.

    Entry points: Semester 1 and 2
    Exit points: Semester 3 and 4

    Seasons:
    - Autumn/Fall = Semester 1 (Entry) or Semester 3 (Exit)
    - Spring = Semester 2 (Entry) or Semester 4 (Exit)
    """
    text = semester_text.upper().strip()

    # Check for explicit semester numbers
    if 'FIRST SEMESTER' in text or 'SEMESTER 1' in text:
        return 'Semester 1' if is_entry else 'Semester 3'
    if 'SECOND SEMESTER' in text or 'SEMESTER 2' in text:
        return 'Semester 2' if is_entry else 'Semester 4'
    if 'THIRD SEMESTER' in text or 'SEMESTER 3' in text:
        return 'Semester 3'
    if 'FOURTH SEMESTER' in text or 'SEMESTER 4' in text:
        return 'Semester 4'

    # Check for seasons
    if 'AUTUMN' in text or 'FALL' in text:
        return 'Semester 1' if is_entry else 'Semester 3'
    if 'SPRING' in text:
        return 'Semester 2' if is_entry else 'Semester 4'
    if 'SUMMER' in text:
        # Summer typically follows spring semester
        return 'Semester 2' if is_entry else 'Semester 4'

    return semester_text  # Return original if no pattern matched


def clean_category(category_text: str) -> str:
    """
    Clean category text by removing ECTS ranges.
    Example: "Compulsory major courses (19-24 ECTS)" -> "Compulsory major courses"
    """
    # Remove ECTS information in parentheses (handling integers and decimals)
    cleaned = re.sub(r'\s*\(\d+(?:[.,]\d+)?[-–]?\d*(?:[.,]\d+)?\s*ECTS\)', '', category_text, flags=re.IGNORECASE)
    # Also remove trailing ECTS info without parentheses
    cleaned = re.sub(r'\s*\d+(?:[.,]\d+)?[-–]?\d*(?:[.,]\d+)?\s*ECTS\s*$', '', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def extract_season_from_course_name(course_name: str) -> tuple[str, str | None]:
    """
    Extract season info from course name if present.
    Returns (cleaned_course_name, season_or_none)
    """
    # Patterns like "- Spring", "- Autumn", "(autumn)", etc.
    patterns = [
        (r'\s*[-–]\s*(Spring|Autumn|Fall|Summer)\s*$', r'\1'),
        (r'\s*\((Spring|Autumn|Fall|Summer)\)\s*$', r'\1'),
    ]

    for pattern, _ in patterns:
        match = re.search(pattern, course_name, re.IGNORECASE)
        if match:
            season = match.group(1)
            cleaned_name = re.sub(pattern, '', course_name, flags=re.IGNORECASE).strip()
            return cleaned_name, season

    return course_name, None


def parse_html_file(filepath: str) -> dict:
    """
    Parse an HTML file and extract course data organized by Entry/Exit and university.

    Returns:
        {
            'Entry': {
                'University Name': [
                    {'course': str, 'ects': str, 'semester': str, 'category': str},
                    ...
                ],
                ...
            },
            'Exit': {
                'University Name': [...],
                ...
            }
        }
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        soup = BeautifulSoup(f.read(), 'lxml')

    result = {'Entry': {}, 'Exit': {}}

    # Find all main content sections
    main_content = soup.find('div', class_='main')
    if not main_content:
        print(f"Warning: Could not find main content in {filepath}")
        return result

    # Track current section (Entry or Exit)
    current_section = None
    current_accordion_group = None

    # Process all frames in order
    frames = main_content.find_all('div', class_='frame', recursive=False)

    for frame in frames:
        # Check for Entry/Exit section headers
        headline_div = frame.find('div', class_='headline')
        if headline_div:
            h2 = headline_div.find('h2')
            if h2:
                h2_text = h2.get_text(strip=True)
                if 'Entry points' in h2_text or 'Entry point' in h2_text:
                    current_section = 'Entry'
                elif 'Exit points' in h2_text or 'Exit point' in h2_text:
                    current_section = 'Exit'

        # Check for accordion groups (university sections)
        accordion_group = frame.find('div', class_='accordion__group')
        if accordion_group and current_section:
            parse_accordion_group(accordion_group, result[current_section], current_section == 'Entry')

    return result


def parse_accordion_group(accordion_group, section_dict: dict, is_entry: bool):
    """Parse an accordion group containing university sections."""
    accordions = accordion_group.find_all('div', class_='accordion', recursive=False)

    for accordion in accordions:
        # Get university name from h3
        h3 = accordion.find('h3')
        if not h3:
            continue
        university_name = h3.get_text(strip=True)

        # Get accordion content
        content = accordion.find('div', class_='accordion__content')
        if not content:
            continue

        courses = parse_accordion_content(content, is_entry)
        if courses:
            if university_name not in section_dict:
                section_dict[university_name] = []
            section_dict[university_name].extend(courses)


def parse_accordion_content(content, is_entry: bool) -> list[dict]:
    """Parse the content of a university accordion section."""
    courses = []
    current_semester = None
    current_category = None

    # Process all elements in order to track context
    for element in content.children:
        if element.name == 'p':
            text = element.get_text(strip=True)

            # Check for semester headers in <strong> tags within <p>
            strong_tag = element.find('strong')
            if strong_tag:
                strong_text = strong_tag.get_text(strip=True)
                if any(sem in strong_text.upper() for sem in ['FIRST SEMESTER', 'SECOND SEMESTER',
                                                                'THIRD SEMESTER', 'FOURTH SEMESTER',
                                                                'SEMESTER']):
                    current_semester = normalize_semester(strong_text, is_entry)
                    current_category = None  # Reset category on new semester

        elif element.name == 'figure':
            # Parse table within figure
            table = element.find('table')
            if table:
                table_courses = parse_course_table(table, current_semester, current_category, is_entry)
                courses.extend(table_courses)

        elif element.name == 'table':
            # Some pages have tables directly without figure wrapper
            table_courses = parse_course_table(element, current_semester, current_category, is_entry)
            courses.extend(table_courses)

    return courses


def parse_course_table(table, default_semester: str | None, default_category: str | None, is_entry: bool) -> list[dict]:
    """Parse a course table and extract course information."""
    courses = []
    current_category = default_category
    current_semester = default_semester

    rows = table.find_all('tr')

    for row in rows:
        cells = row.find_all('td')
        if len(cells) < 2:
            continue

        first_cell = cells[0]
        second_cell = cells[1]

        first_text = first_cell.get_text(strip=True)
        ects_text = second_cell.get_text(strip=True)

        # Check if this is a category/header row
        strong = first_cell.find('strong')
        if strong:
            strong_text = strong.get_text(strip=True)

            # Check if it's a semester indicator
            if any(sem in strong_text.upper() for sem in ['FIRST SEMESTER', 'SECOND SEMESTER',
                                                           'THIRD SEMESTER', 'FOURTH SEMESTER']):
                current_semester = normalize_semester(strong_text, is_entry)
                continue

            # Check if it contains category keywords
            category_keywords = ['compulsory', 'optional', 'elective', 'i&e', 'courses',
                                'mandatory', 'select', 'conditionally']

            # It is a category if it matches keywords OR if it's bold and the second cell is "ECTS" header
            is_category_header = any(kw in strong_text.lower() for kw in category_keywords)
            if not is_category_header and 'ECTS' in ects_text.upper():
                is_category_header = True

            if is_category_header:
                current_category = clean_category(strong_text)
                # Skip if no ECTS value (pure header row) or if it's the ECTS header itself
                if not ects_text or ects_text == '\xa0' or ects_text.strip() == '' or 'ECTS' in ects_text.upper():
                    continue

        # Skip header rows (like "Courses" / "ECTS")
        if first_text.upper() in ['COURSES', 'COURSE', 'COURSE NAME'] or 'ECTS' in first_text.upper():
            # But this might also be a category header with "Courses" in the name
            if 'ECTS' in ects_text.upper():
                continue

        # Skip if second cell is empty or just ECTS header
        if not ects_text or ects_text == '\xa0' or 'ECTS' in ects_text.upper():
            continue

        # This should be a course row
        course_name = first_text

        # Skip if the course name looks like a category
        if strong and strong.get_text(strip=True) == first_text:
            # The entire first cell is bold - likely a category, not a course
            continue

        # Extract season from course name if present
        course_name_clean, season = extract_season_from_course_name(course_name)

        # Determine final semester
        final_semester = current_semester
        if season:
            final_semester = normalize_semester(season, is_entry)

        courses.append({
            'course': course_name_clean,
            'ects': ects_text,
            'semester': final_semester or 'Unknown',
            'category': current_category or 'Unknown'
        })

    return courses


def get_gspread_client():
    """Authenticate and return a gspread client using OAuth for personal Drive access."""
    try:
        script_dir = Path(__file__).parent
        creds_path = script_dir / 'credentials.json'
        token_path = script_dir / 'token.json'

        if not creds_path.exists():
            print(f"Error: credentials.json not found at {creds_path}")
            print("To create sheets in your personal Drive:")
            print("1. Go to Google Cloud Console (https://console.cloud.google.com/)")
            print("2. Create a Project (if you haven't already)")
            print("3. Enable 'Google Sheets API' and 'Google Drive API'")
            print("4. Go to APIs & Services > Credentials")
            print("5. Create Credentials > OAuth client ID > Application type: Desktop app")
            print("6. Download the JSON file, rename it to 'credentials.json', and save it in this folder.")
            return None

        # This will open a browser window for authentication
        gc = gspread.oauth(
            credentials_filename=str(creds_path),
            authorized_user_filename=str(token_path)
        )
        return gc
    except Exception as e:
        print(f"Authentication error: {e}")
        return None


from google.oauth2.credentials import Credentials

def get_drive_service():
    """Get the Google Drive API service using the saved token."""
    script_dir = Path(__file__).parent
    token_path = script_dir / 'token.json'

    if not token_path.exists():
        return None

    creds = Credentials.from_authorized_user_file(str(token_path))
    return build('drive', 'v3', credentials=creds)


def get_or_create_folder(drive_service, folder_name, parent_id=None):
    """Find or create a folder in Google Drive."""
    query = f"mimeType='application/vnd.google-apps.folder' and name='{folder_name}' and trashed=false"
    if parent_id:
        query += f" and '{parent_id}' in parents"

    results = drive_service.files().list(q=query, fields="files(id, name)").execute()
    files = results.get('files', [])

    if files:
        print(f"    Found existing folder: {folder_name}")
        return files[0]['id']
    else:
        file_metadata = {
            'name': folder_name,
            'mimeType': 'application/vnd.google-apps.folder'
        }
        if parent_id:
            file_metadata['parents'] = [parent_id]

        file = drive_service.files().create(body=file_metadata, fields='id').execute()
        print(f"    Created new folder: {folder_name}")
        return file.get('id')


def upload_to_google_sheets(client, drive_service, university_data: dict, path_name: str, folder_name: str, parent_folder_id: str):
    """Upload data to a Google Sheet inside a specific folder."""
    sheet_title = f"{folder_name} - {path_name}"

    try:
        # Check if spreadsheet exists in the folder
        query = f"mimeType='application/vnd.google-apps.spreadsheet' and name='{sheet_title}' and '{parent_folder_id}' in parents and trashed=false"
        results = drive_service.files().list(q=query, fields="files(id)").execute()
        files = results.get('files', [])

        if files:
            sh = client.open_by_key(files[0]['id'])
            print(f"    Opened existing spreadsheet: {sheet_title}")
        else:
            sh = client.create(sheet_title, folder_id=parent_folder_id)
            print(f"    Created new spreadsheet: {sheet_title}")

        # Process each university
        existing_worksheets = {ws.title: ws for ws in sh.worksheets()}

        for university_name, courses in university_data.items():
            # Clean sheet name (Google Sheets has 100 char limit, but let's be safe)
            sheet_name = university_name[:50].replace('/', '-').replace('\\', '-').replace('*', '').replace('?', '').replace('[', '').replace(']', '')

            if sheet_name in existing_worksheets:
                ws = existing_worksheets[sheet_name]
                ws.clear()
            else:
                ws = sh.add_worksheet(title=sheet_name, rows=100, cols=20)

            # Prepare data
            headers = ['Course Name', 'ECTS', 'Semester', 'Category', 'Course URL', 'Interest Level (0-5)']
            data = [headers]

            for course in courses:
                row = [
                    course['course'],
                    course['ects'],
                    course['semester'],
                    course['category'],
                    '',  # Course URL
                    ''   # Interest Level
                ]
                data.append(row)

            # Write data
            ws.update(data)

            # Format header
            ws.format('A1:F1', {'textFormat': {'bold': True}})

            # Add basic filter (closest to "Table" object)
            ws.set_basic_filter(1, 1, len(data), len(headers))

            # Auto-resize columns (approximate)
            # We use batch_update to set column widths
            requests = []
            column_widths = [
                (0, 1, 30),    # A (Index) - small
                (1, 2, 400),   # Course Name - wide
                (2, 3, 60),    # ECTS
                (3, 4, 120),   # Semester
                (4, 5, 250),   # Category
                (5, 6, 250),   # URL
                (6, 7, 120)    # Interest
            ]

            for start, end, width in column_widths:
                requests.append({
                    "updateDimensionProperties": {
                        "range": {
                            "sheetId": ws.id,
                            "dimension": "COLUMNS",
                            "startIndex": start,
                            "endIndex": end
                        },
                        "properties": {
                            "pixelSize": width
                        },
                        "fields": "pixelSize"
                    }
                })

            if requests:
                sh.batch_update({'requests': requests})

            time.sleep(1) # Avoid hitting rate limits

        # Remove default 'Sheet1' if it exists and we added others
        if 'Sheet1' in existing_worksheets and len(sh.worksheets()) > 1:
            try:
                sh.del_worksheet(existing_worksheets['Sheet1'])
            except:
                pass

    except Exception as e:
        print(f"    Error uploading to Google Sheets: {e}")


def process_all_files(input_dir: str, output_dir: str):
    """Process all HTML files and upload to Google Sheets."""
    input_path = Path(input_dir)

    # Authenticate gspread (this will create token.json if needed)
    client = get_gspread_client()
    if not client:
        return

    # Setup Drive folders
    print("Setting up Google Drive folders...")
    drive_service = get_drive_service()
    if not drive_service:
        print("Error: Could not initialize Drive service. token.json missing?")
        return

    root_folder_id = get_or_create_folder(drive_service, "EIT Digital Master School")
    entry_folder_id = get_or_create_folder(drive_service, "Entry", root_folder_id)
    exit_folder_id = get_or_create_folder(drive_service, "Exit", root_folder_id)

    # Process each HTML file
    htm_files = list(input_path.glob('*.htm'))

    if not htm_files:
        print(f"No .htm files found in {input_dir}")
        return

    print(f"Found {len(htm_files)} HTML files to process")

    for htm_file in htm_files:
        print(f"\nProcessing: {htm_file.name}")

        # Extract path name for output filename
        path_name = extract_path_name(htm_file.name)
        print(f"  Path name: {path_name}")

        # Parse the HTML file
        data = parse_html_file(str(htm_file))

        # Upload Entry data
        if data['Entry']:
            upload_to_google_sheets(client, drive_service, data['Entry'], path_name, "Entry", entry_folder_id)
        else:
            print(f"  No Entry data found")

        # Upload Exit data
        if data['Exit']:
            upload_to_google_sheets(client, drive_service, data['Exit'], path_name, "Exit", exit_folder_id)
        else:
            print(f"  No Exit data found")


def main():
    """Main entry point."""
    # Determine paths relative to script location
    script_dir = Path(__file__).parent
    input_dir = script_dir / 'inputs'
    output_dir = script_dir / 'outputs' # Not used for files anymore, but maybe for logs?

    print("EIT Curricula HTML-to-Google Sheets Parser")
    print("=" * 50)
    print(f"Input directory: {input_dir}")

    if not input_dir.exists():
        print(f"Error: Input directory does not exist: {input_dir}")
        return 1

    process_all_files(str(input_dir), str(output_dir))

    print("\n" + "=" * 50)
    print("Processing complete!")
    return 0


if __name__ == '__main__':
    exit(main())

