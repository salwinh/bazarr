# coding=utf-8
from __future__ import absolute_import
import logging
import re

from subliminal.providers.napiprojekt import NapiProjektProvider as _NapiProjektProvider, \
    NapiProjektSubtitle as _NapiProjektSubtitle, get_subhash
from subzero.language import Language
from subliminal.subtitle import guess_matches
from subliminal.video import Episode, Movie
from subliminal_patch.utils import fix_inconsistent_naming as _fix_inconsistent_naming
from bs4 import BeautifulSoup
from guessit import guessit

logger = logging.getLogger(__name__)

# Maximum pages to scrape (safety limit)
MAX_PAGES = 20


def fix_inconsistent_naming(title):
    return _fix_inconsistent_naming(title, {}, True)


def _normalize_resolution(res_string):
    """Convert resolution strings to standard format.
    
    Examples:
        "1920x800" -> "1080p" (width-based)
        "3840x1604" -> "2160p" 
        "1280x534" -> "720p"
        "1080p" -> "1080p"
    """
    if not res_string:
        return None
    
    res_string = str(res_string).strip()
    
    # Already normalized (e.g., "1080p", "720p")
    if re.match(r'^\d+p$', res_string):
        return res_string
    
    # Parse WIDTHxHEIGHT format (e.g., "1920x800", "3840x1604")
    match = re.match(r'(\d+)x(\d+)', res_string)
    if match:
        width = int(match.group(1))
        # Map width to standard resolution
        if width >= 3840:
            return "2160p"
        elif width >= 1920:
            return "1080p"
        elif width >= 1280:
            return "720p"
        elif width >= 720:
            return "480p"
        else:
            return "sd"
    
    return None


def _fps_match(video_fps, subtitle_fps):
    """Check if FPS values match (with tolerance for common equivalents).
    
    Common equivalent FPS groups:
    - 23.976, 23.98, 24.0 (film)
    - 25.0 (PAL)
    - 29.97, 30.0 (NTSC)
    """
    if not video_fps or not subtitle_fps:
        return False
    
    try:
        v_fps = float(video_fps)
        s_fps = float(subtitle_fps)
    except (ValueError, TypeError):
        return False
    
    # Exact match
    if abs(v_fps - s_fps) < 0.01:
        return True
    
    # Film equivalents (23.976, 23.98, 24.0)
    film_fps = {23.976, 23.98, 24.0}
    if v_fps in film_fps or (23.9 <= v_fps <= 24.1):
        if s_fps in film_fps or (23.9 <= s_fps <= 24.1):
            return True
    
    # NTSC equivalents (29.97, 30.0)
    ntsc_fps = {29.97, 30.0}
    if v_fps in ntsc_fps or (29.9 <= v_fps <= 30.1):
        if s_fps in ntsc_fps or (29.9 <= s_fps <= 30.1):
            return True
    
    return False


class NapiProjektSubtitle(_NapiProjektSubtitle):
    def __init__(self, language, hash, release_info, matches=None,
                 scraped_resolution=None, scraped_fps=None):
        super(NapiProjektSubtitle, self).__init__(language, hash)
        self.release_info = release_info
        self.matches = matches
        self.scraped_resolution = scraped_resolution
        self.scraped_fps = scraped_fps

    def __repr__(self):
        return '<%s %r [%s]>' % (
            self.__class__.__name__, self.release_info, self.language)

    def get_matches(self, video):
        matches = super().get_matches(video)
        if self.matches is not None:
            matches |= self.matches
        
        # Add resolution match if scraped resolution matches video
        if self.scraped_resolution and hasattr(video, 'resolution') and video.resolution:
            video_res = _normalize_resolution(video.resolution)
            scraped_res = _normalize_resolution(self.scraped_resolution)
            if video_res and scraped_res and video_res == scraped_res:
                matches.add('resolution')
                logger.debug(f'Napiprojekt resolution MATCH: video={video_res}, subtitle={scraped_res}')
            else:
                logger.debug(f'Napiprojekt resolution NO match: video={video_res}, subtitle={scraped_res}')
        
        # Add video_codec match if FPS matches (FPS is a good indicator of matching encode)
        if self.scraped_fps and hasattr(video, 'video_codec'):
            video_fps = getattr(video, 'fps', None)
            if video_fps and _fps_match(video_fps, self.scraped_fps):
                matches.add('video_codec')  # Use video_codec as proxy for FPS match
                logger.debug(f'Napiprojekt FPS MATCH: video={video_fps}, subtitle={self.scraped_fps}')
        
        return matches


class NapiProjektProvider(_NapiProjektProvider):
    languages = {Language.fromalpha2(l) for l in ['pl']}
    video_types = (Episode, Movie)
    subtitle_class = NapiProjektSubtitle

    def __init__(self, only_authors=None, only_real_names=None):
        super().__init__()
        self.only_authors = only_authors
        self.only_real_names = only_real_names

    def query(self, language, hash):
        params = {
            'v': 'dreambox',
            'kolejka': 'false',
            'nick': '',
            'pass': '',
            'napios': 'Linux',
            'l': language.alpha2.upper(),
            'f': hash,
            't': get_subhash(hash)}
        logger.info('Searching subtitle %r', params)
        r = self.session.get(self.server_url, params=params, timeout=10)
        r.raise_for_status()

        # handle subtitles not found and errors
        if r.content[:4] == b'NPc0':
            logger.debug('No subtitles found')
            return None

        subtitle = self.subtitle_class(language, hash, release_info=hash)
        subtitle.content = r.content
        logger.debug('Found subtitle %r', subtitle)

        return subtitle

    def list_subtitles(self, video, languages):
        def flatten(nested_list):
            """Flatten a nested list."""
            return [item for sublist in nested_list for item in sublist]

        # Determine the source of subtitles based on conditions
        hash_subtitles = []
        if not (self.only_authors or self.only_real_names):
            hash_subtitles = [
                subtitle
                for language in languages
                if (subtitle := self.query(language, video.hashes.get('napiprojekt'))) is not None
            ]

        # Scrape additional subtitles (with pagination)
        scraped_subtitles = flatten([self._scrape(video, language) for language in languages])

        logger.info(f'Napiprojekt: Found {len(hash_subtitles)} hash subtitles and {len(scraped_subtitles)} scraped subtitles')
        return hash_subtitles + scraped_subtitles

    def download_subtitle(self, subtitle):
        if subtitle.content is not None:
            return
        subtitle.content = self.query(subtitle.language, subtitle.hash).content

    def _scrape(self, video, language):
        if language.alpha2 != 'pl':
            return []
        title, matches = self._find_title(video)

        if title is None:
            return []
        
        episode = f'-s{video.season:02d}e{video.episode:02d}' if isinstance(
            video, Episode) else ''
        
        all_subtitles = []
        
        # Fetch all pages
        for page in range(1, MAX_PAGES + 1):
            page_subtitles = self._scrape_page(video, language, title, episode, page, matches)
            
            if not page_subtitles:
                # No more subtitles on this page, stop
                logger.debug(f'Napiprojekt: No subtitles on page {page}, stopping pagination')
                break
            
            all_subtitles.extend(page_subtitles)
            logger.debug(f'Napiprojekt: Fetched {len(page_subtitles)} subtitles from page {page}')
        
        logger.info(f'Napiprojekt: Total {len(all_subtitles)} subtitles scraped for {title}')
        return all_subtitles

    def _scrape_page(self, video, language, title, episode, page, matches):
        """Scrape a single page of subtitles."""
        try:
            # URL format: napisy{page},7,0-dla-{title}{episode}
            url = f'https://www.napiprojekt.pl/napisy{page},7,0-dla-{title}{episode}'
            response = self.session.get(url, timeout=15)
            response.raise_for_status()
        except Exception as e:
            logger.warning(f'Napiprojekt: Failed to fetch page {page}: {e}')
            return []
        
        soup = BeautifulSoup(response.content, 'html.parser')
        subtitles = []

        # Find all rows with titles and napiprojekt links
        rows = soup.find_all("tr", title=True)
        
        if not rows:
            return []

        for row in rows:
            for link in row.find_all('a'):
                if 'class' in link.attrs and 'tableA' in link.attrs['class']:
                    row_title = row['title']
                    hash = link.attrs['href'][len('napiprojekt:'):]

                    data = row.find_all('p')

                    size = data[1].contents[0] if len(data) > 1 and data[1].contents else ""
                    length = data[3].contents[0] if len(data) > 3 and data[3].contents else ""
                    author = data[4].contents[0] if len(data) > 4 and data[4].contents else ""
                    added = data[5].contents[0] if len(data) > 5 and data[5].contents else ""

                    if author == "":
                        match = re.search(r"<b>Autor:</b> (.*?)\(", row_title)
                        if match:
                            author = match.group(1).strip()
                        else:
                            author = ""

                    if self.only_authors:
                        if author.lower() in ["brak", "automat", "si", "chatgpt", "ai", "robot", "maszynowe", "tłumaczenie maszynowe"]:
                            continue

                    if self.only_real_names:
                        if not (re.match(r'^(?=(?:.*[A-Z]){2})(?=.*[a-z]).*$', author) or
                                re.match(r'^\w+\s\w+$', author)):
                            continue

                    match = re.search(r"<b>Video rozdzielczość:</b> (.*?)<", row_title)
                    if match:
                        resolution = match.group(1).strip()
                    else:
                        resolution = ""

                    match = re.search(r"<b>Video FPS:</b> (.*?)<", row_title)
                    if match:
                        fps = match.group(1).strip()
                    else:
                        fps = ""

                    release_info = "Autor: " + author + " | " + resolution + " | " + fps + " | " + size + " | " + added + " | " + length
                    subtitles.append(
                        NapiProjektSubtitle(language,
                                            hash,
                                            release_info=release_info,
                                            matches=matches | ({'season', 'episode'} if episode else set()),
                                            scraped_resolution=resolution,
                                            scraped_fps=fps))

        return subtitles

    def _find_title(self, video):
        search_response = self.session.post('https://www.napiprojekt.pl/ajax/search_catalog.php', {
            'queryString': video.series if isinstance(video, Episode) else video.title,
            'queryKind': 1 if isinstance(video, Episode) else 2,
            'queryYear': str(video.year) if video.year is not None else '',
            'associate': '',
        })
        search_response.raise_for_status()
        soup = BeautifulSoup(search_response.content, 'html.parser')
        imdb_id = video.series_imdb_id if isinstance(
            video, Episode) else video.imdb_id

        def match_title_tag(
                tag):
            return tag.name == 'a' and 'class' in tag.attrs and 'movieTitleCat' in tag.attrs[
                'class'] and 'href' in tag.attrs

        if imdb_id:
            for entry in soup.find_all(lambda tag: tag.name == 'div' and 'greyBoxCatcher' in tag['class']):
                if entry.find_all(href=lambda href: href and href.startswith(f'https://www.imdb.com/title/{imdb_id}')):
                    for link in entry.find_all(match_title_tag):
                        return link.attrs['href'][len('napisy-'):], \
                               {'series', 'year', 'series_imdb_id'} if isinstance(
                                   video, Episode) else {'title', 'year', 'imdb_id'}

        type = 'episode' if isinstance(video, Episode) else 'movie'
        for link in soup.find_all(match_title_tag):
            title = fix_inconsistent_naming(str(link.contents[0].string))
            matches = guess_matches(video, guessit(title, {'type': type}))
            if video.year:
                matches |= {'year'}
            if isinstance(video, Episode):
                if title == fix_inconsistent_naming(video.series):
                    matches |= {'series'}
            else:
                if title == fix_inconsistent_naming(video.title):
                    matches |= {'title'}
            return link.attrs['href'][len('napisy-'):], matches

        return None, None
