from flask import render_template, flash, redirect, url_for, request, make_response, abort
from flask_babel import _
from app import app, db, limiter
from app.explore.forms import ExploreSearchForm, EmptyForm
from flask_login import current_user, login_user, logout_user, login_required
from app.models import Recipe, NutritionalInfo
from urllib.parse import quote, unquote, urlparse, urlsplit
from PIL import Image
from urllib.request import urlopen, Request
from mimetypes import guess_type
from pathlib import Path
from bs4 import BeautifulSoup
from fake_useragent import UserAgent
from weasyprint import HTML
from weasyprint.urls import URLFetcher, URLFetcherResponse
from recipe_scrapers import scrape_html
import secrets, time, random, os, imghdr, requests, re, urllib.request, io, base64, cloudscraper
from cloudscraper.exceptions import CloudflareCode1020, CloudflareException
from app.explore import bp
from config import Config

# Helpers for Explore pagination
EXPLORE_PAGE_SIZES = (16, 32, 64)
def explorePageSize(value):
    default = app.config['EXPLORE_RECIPES_PER_PAGE']
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return value if value in EXPLORE_PAGE_SIZES else default
def explorePageNumbers(page, last_page, neighbours=2):
    if last_page <= neighbours * 2 + 5:
        return list(range(1, last_page + 1))
    width = neighbours * 2 + 1
    first_number = min(max(2, page - neighbours), last_page - width)
    last_number = first_number + width - 1
    numbers = [1]
    if first_number > 2:
        numbers.append(2 if first_number == 3 else None)
    numbers.extend(range(first_number, last_number + 1))
    if last_number < last_page - 1:
        numbers.append(
            last_page - 1 if last_number == last_page - 2 else None
        )
    numbers.append(last_page)
    return numbers

@bp.route('/explore', methods=['GET', 'POST'])
@limiter.limit(Config.DEFAULT_RATE_LIMIT)
def explore():
    recipes_all = []
    count_all = 1
    with open(app.root_path + '/static/explore-all-randomized.txt', 'r', encoding='utf-8') as readfile_all:
        for line in readfile_all:
            x_all = line.split(';', 2)
            if len(x_all) == 2:
                x_all.append(' ')
            if len(x_all) < 2:
                continue
            url_all = urlparse(x_all[0]).netloc
            new_url_all = url_all.replace('www.', '')
            newline_all = [x_all[1], new_url_all, x_all[0], count_all, x_all[2]]
            recipes_all.append(newline_all)
            count_all += 1
            # Show 25 recipes on the Explore page
            if count_all > 25:
                break
    rec_all = recipes_all
    defaults = ['default01.png', 'default02.png', 'default03.png', 'default04.png', 'default05.png', 'default06.png', 'default07.png',
        'default08.png', 'default09.png', 'default10.png', 'default11.png', 'default12.png', 'default13.png', 'default14.png',
        'default15.png', 'default16.png', 'default17.png', 'default18.png', 'default19.png', 'default20.png', 'default21.png',
        'default22.png', 'default23.png', 'default24.png', 'default25.png', 'default26.png', 'default27.png']
    random.shuffle(defaults)
    default_photos = (defaults * (100 // len(defaults) + 1))[:100]
    form = ExploreSearchForm()
    if form.validate_on_submit():
        per_page = explorePageSize(request.form.get('per_page'))
        return redirect(url_for('explore.exploreSearch', query=form.search.data, per_page=per_page))
    return render_template('explore.html', title=_('Explore'),
        mdescription=_('Explore page allows you to browse and search a collection of over 100,000 recipes.'),
        rec_all=rec_all, form=form, default_photos=default_photos)

@bp.route('/explore/search')
@limiter.limit(Config.DEFAULT_RATE_LIMIT)
def exploreSearch():
    # the query, example is search?query=garlic+shrimp which translates to "garlic shrimp"
    query_string = request.args.get('query')
    # subset of all_recipes in which all parts of query string are present in title
    # it has 6 items per recipe: title, shortened url, full url, all_recipes count, photo url, recipes count
    recipes = []
    # 2D array of all recipes in explore-all-randomized.txt file
    # it has 5 items per recipe: title, shortened url, full url, all_recipes count, photo url
    all_recipes = []
    count = 1
    if query_string:
        readfile = open(
            app.root_path + "/static/explore-all-randomized.txt", "r", encoding="utf-8"
        )
        filelines = readfile.readlines()
        recipes = []
        for count, line in enumerate(filelines, start=1):
            x = line.split(";")
            if len(x) < 2:
                continue
            if len(x) == 2:
                x.append(" ")
            url = urlparse(x[0]).netloc
            new_url = url.replace("www.","")
            newline = [x[1], new_url, x[0], count, x[2]]
            all_recipes.append(newline)
        readfile.close()
        query_items = query_string.split(" ")
        # rec_count is number of recipes in recipes array
        rec_count = 1
        for recipe in all_recipes:
            is_good = True
            for item in query_items:
                if item.lower() not in recipe[0].lower():
                    is_good = False
                    # Break out of inner loop if any item not found in query string, more efficient
                    break
            if is_good == True:
                new_rec = recipe
                # append 6th item (index of 5) to recipes, recipes count
                new_rec.append(rec_count)
                recipes.append(new_rec)
                rec_count += 1
    else:
        filelines = []
    # Recipes per page
    per_page = explorePageSize(request.args.get('per_page'))
    # Total matching recipes and number of pages
    rec_count = len(recipes)
    last_page = max(1, (rec_count + per_page - 1) // per_page)
    # Keep requested page within the available range
    page = request.args.get('page', 1, type=int)
    page = max(1, min(page, last_page))
    # Recipes for the current page
    start = (page - 1) * per_page
    recipes_page = recipes[start:start + per_page]
    # First and last recipe numbers displayed in pagination
    rec_first = start + 1 if rec_count else 0
    rec_last = min(start + per_page, rec_count)
    # Numbered pagination for desktop and mobile
    page_numbers = explorePageNumbers(page, last_page)
    page_numbers_mobile = explorePageNumbers(page, last_page, neighbours=1)
    # Default photos are shuffled and displayed immediately on page load
    # Photos are later loaded client side from recipe websites and replace defaults upon successful loading
    defaults = ['default01.png', 'default02.png', 'default03.png', 'default04.png', 'default05.png', 'default06.png', 'default07.png',
        'default08.png', 'default09.png', 'default10.png', 'default11.png', 'default12.png', 'default13.png', 'default14.png',
        'default15.png', 'default16.png', 'default17.png', 'default18.png', 'default19.png', 'default20.png', 'default21.png',
        'default22.png', 'default23.png', 'default24.png', 'default25.png', 'default26.png', 'default27.png']
    random.shuffle(defaults)
    default_photos = (defaults * (100 // len(defaults) + 1))[:100]
    return render_template('explore-search.html', title=_('Explore Search'),
        mdescription=_('Search results for the Explore page, all matching recipes are shown here.'), recipes=recipes_page, page=page, 
        last_page=last_page, per_page=per_page, page_sizes=EXPLORE_PAGE_SIZES, page_numbers=page_numbers, 
        page_numbers_mobile=page_numbers_mobile, rec_first=rec_first, rec_last=rec_last, rec_count=rec_count,
        query_string=query_string, default_photos=default_photos)

@bp.route('/explore/group/<group>')
@limiter.limit(Config.DEFAULT_RATE_LIMIT)
def exploreGroup(group):
    if group == "all":
        group_title = _('All Recipes 🍽️')
        readfile = open(app.root_path + "/static/explore-all-randomized.txt", "r", encoding="utf-8")
    elif group == "30-minute":
        group_title = _('30 Minute')
        readfile = open(app.root_path + "/static/explore-30minute-randomized.txt", "r", encoding="utf-8")
    elif group == "air-fryer":
        group_title = _('Air Fryer')
        readfile = open(app.root_path + "/static/explore-airfryer-randomized.txt", "r", encoding="utf-8")
    elif group == "beef":
        group_title = _('Beef')
        readfile = open(app.root_path + "/static/explore-beef-randomized.txt", "r", encoding="utf-8")
    elif group == "breakfast":
        group_title = _('Breakfast')
        readfile = open(app.root_path + "/static/explore-breakfast-randomized.txt", "r", encoding="utf-8")
    elif group == "chicken":
        group_title = _('Chicken')
        readfile = open(app.root_path + "/static/explore-chicken-randomized.txt", "r", encoding="utf-8")
    elif group == "dessert":
        group_title = _('Dessert')
        readfile = open(app.root_path + "/static/explore-dessert-randomized.txt", "r", encoding="utf-8")
    elif group == "dinner":
        group_title = _('Dinner')
        readfile = open(app.root_path + "/static/explore-dinner-randomized.txt", "r", encoding="utf-8")
    elif group == "drinks":
        group_title = _('Drinks')
        readfile = open(app.root_path + "/static/explore-drinks-randomized.txt", "r", encoding="utf-8")
    elif group == "low-carb":
        group_title = _('Low Carb')
        readfile = open(app.root_path + "/static/explore-lowcarb-randomized.txt", "r", encoding="utf-8")
    elif group == "lunch":
        group_title = _('Lunch')
        readfile = open(app.root_path + "/static/explore-lunch-randomized.txt", "r", encoding="utf-8")
    elif group == "salads":
        group_title = _('Salads')
        readfile = open(app.root_path + "/static/explore-salads-randomized.txt", "r", encoding="utf-8")
    elif group == "seafood":
        group_title = _('Seafood')
        readfile = open(app.root_path + "/static/explore-seafood-randomized.txt", "r", encoding="utf-8")
    elif group == "slow-cooker":
        group_title = _('Slow Cooker')
        readfile = open(app.root_path + "/static/explore-slowcooker-randomized.txt", "r", encoding="utf-8")
    elif group == "snacks":
        group_title = _('Snacks')
        readfile = open(app.root_path + "/static/explore-snacks-randomized.txt", "r", encoding="utf-8")
    elif group == "soup":
        group_title = _('Soup')
        readfile = open(app.root_path + "/static/explore-soup-randomized.txt", "r", encoding="utf-8")
    elif group == "vegetarian":
        group_title = _('Vegetarian')
        readfile = open(app.root_path + "/static/explore-vegetarian-randomized.txt", "r", encoding="utf-8")
    elif group == "australia":
        group_title = _('Australia')
        readfile = open(app.root_path + "/static/explore-australia-randomized.txt", "r", encoding="utf-8")
    elif group == "austria":
        group_title = _('Austria')
        readfile = open(app.root_path + "/static/explore-austria-randomized.txt", "r", encoding="utf-8")
    elif group == "belgium":
        group_title = _('Belgium')
        readfile = open(app.root_path + "/static/explore-belgium-randomized.txt", "r", encoding="utf-8")
    elif group == "canada":
        group_title = _('Canada')
        readfile = open(app.root_path + "/static/explore-canada-randomized.txt", "r", encoding="utf-8")
    elif group == "denmark":
        group_title = _('Denmark')
        readfile = open(app.root_path + "/static/explore-denmark-randomized.txt", "r", encoding="utf-8")
    elif group == "france":
        group_title = _('France')
        readfile = open(app.root_path + "/static/explore-france-randomized.txt", "r", encoding="utf-8")
    elif group == "germany":
        group_title = _('Germany')
        readfile = open(app.root_path + "/static/explore-germany-randomized.txt", "r", encoding="utf-8")
    elif group == "greece":
        group_title = _('Greece')
        readfile = open(app.root_path + "/static/explore-greece-randomized.txt", "r", encoding="utf-8")
    elif group == "india":
        group_title = _('India')
        readfile = open(app.root_path + "/static/explore-india-randomized.txt", "r", encoding="utf-8")
    elif group == "ireland":
        group_title = _('Ireland')
        readfile = open(app.root_path + "/static/explore-ireland-randomized.txt", "r", encoding="utf-8")
    elif group == "italy":
        group_title = _('Italy')
        readfile = open(app.root_path + "/static/explore-italy-randomized.txt", "r", encoding="utf-8")
    elif group == "japan":
        group_title = _('Japan')
        readfile = open(app.root_path + "/static/explore-japan-randomized.txt", "r", encoding="utf-8")
    elif group == "netherlands":
        group_title = _('Netherlands')
        readfile = open(app.root_path + "/static/explore-netherlands-randomized.txt", "r", encoding="utf-8")
    elif group == "philippines":
        group_title = _('Philippines')
        readfile = open(app.root_path + "/static/explore-philippines-randomized.txt", "r", encoding="utf-8")
    elif group == "poland":
        group_title = _('Poland')
        readfile = open(app.root_path + "/static/explore-poland-randomized.txt", "r", encoding="utf-8")
    elif group == "spain":
        group_title = _('Spain')
        readfile = open(app.root_path + "/static/explore-spain-randomized.txt", "r", encoding="utf-8")
    elif group == "sweden":
        group_title = _('Sweden')
        readfile = open(app.root_path + "/static/explore-sweden-randomized.txt", "r", encoding="utf-8")
    elif group == "switzerland":
        group_title = _('Switzerland')
        readfile = open(app.root_path + "/static/explore-switzerland-randomized.txt", "r", encoding="utf-8")
    elif group == "unitedkingdom":
        group_title = _('United Kingdom')
        readfile = open(app.root_path + "/static/explore-unitedkingdom-randomized.txt", "r", encoding="utf-8")
    elif group == "unitedstates":
        group_title = _('United States')
        readfile = open(app.root_path + "/static/explore-unitedstates-randomized.txt", "r", encoding="utf-8")
    else:
        group_title = _('Error')
        readfile = open(app.root_path + "/static/explore-blank.txt", "r", encoding="utf-8")
    filelines = readfile.readlines()
    recipes = []
    for count, line in enumerate(filelines, start=1):
        x = line.split(";")
        if len(x) < 2:
            continue
        if len(x) == 2:
            x.append(" ")
        url = urlparse(x[0]).netloc
        new_url = url.replace("www.","")
        newline = [x[1], new_url, x[0], count, x[2]]
        recipes.append(newline)
    readfile.close()
    # Recipes per page
    per_page = explorePageSize(request.args.get('per_page'))
    # Total recipes and number of pages
    rec_count = len(recipes)
    last_page = max(1, (rec_count + per_page - 1) // per_page)
    # Keep requested page within the available range
    page = request.args.get('page', 1, type=int)
    page = max(1, min(page, last_page))
    # Recipes for the current page
    start = (page - 1) * per_page
    recipes_page = recipes[start:start + per_page]
    # First and last recipe numbers displayed in pagination
    rec_first = start + 1 if rec_count else 0
    rec_last = min(start + per_page, rec_count)
    # Numbered pagination for desktop and mobile
    page_numbers = explorePageNumbers(page, last_page)
    page_numbers_mobile = explorePageNumbers(page, last_page, neighbours=1)
    # Default photos are shuffled and displayed immediately on page load
    # Photos are later loaded client side from recipe websites and replace defaults upon successful loading
    defaults = ['default01.png', 'default02.png', 'default03.png', 'default04.png', 'default05.png', 'default06.png', 'default07.png',
        'default08.png', 'default09.png', 'default10.png', 'default11.png', 'default12.png', 'default13.png', 'default14.png',
        'default15.png', 'default16.png', 'default17.png', 'default18.png', 'default19.png', 'default20.png', 'default21.png',
        'default22.png', 'default23.png', 'default24.png', 'default25.png', 'default26.png', 'default27.png']
    random.shuffle(defaults)
    default_photos = (defaults * (100 // len(defaults) + 1))[:100]
    return render_template('explore-group.html', title=group_title, mdescription=_('All recipes are listed for the selected Explore category.'),
        recipes=recipes_page, group=group, group_title=group_title, page=page,
        last_page=last_page, per_page=per_page, page_sizes=EXPLORE_PAGE_SIZES, page_numbers=page_numbers,
        page_numbers_mobile=page_numbers_mobile, rec_first=rec_first, rec_last=rec_last, rec_count=rec_count,
        default_photos=default_photos)

# Functions for parsing data from WP Recipe Maker Wordpress plugin
# Used by exploreRecipeDetail route
def get_wprm_servings(soup):
    servings_1 = soup.find('span',class_='wprm-recipe-servings-with-unit')
    try:
        servings_2 = servings_1.find('span',class_='wprm-recipe-servings')
    except:
        servings_2 = None
    if servings_2:
        servings = servings_2.get_text()
        try:
            servings = int(servings)
        except ValueError:
            servings = None
    else:
        servings = None
    return servings
def get_wprm_calories(soup):
    calories_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-calories')
    try:
        calories_2 = calories_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        calories_2 = None
    if calories_2:
        calories = calories_2.get_text()
        try:
            calories = int(round(float(calories)))
        except ValueError:
            calories = None
    else:
        calories = None
    return calories
def get_wprm_carbs(soup):
    carbs_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-carbohydrates')
    try:
        carbs_2 = carbs_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        carbs_2 = None
    if carbs_2:
        carbs = carbs_2.get_text()
        try:
            carbs = int(round(float(carbs)))
        except ValueError:
            carbs = None
    else:
        carbs = None
    return carbs    
def get_wprm_protein(soup):
    protein_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-protein')
    try:
        protein_2 = protein_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        protein_2 = None
    if protein_2:
        protein = protein_2.get_text()
        try:
            protein = int(round(float(protein)))
        except ValueError:
            protein = None
    else:
        protein = None
    return protein
def get_wprm_fat(soup):
    fat_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-fat')
    try:
        fat_2 = fat_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        fat_2 = None
    if fat_2:
        fat = fat_2.get_text()
        try:
            fat = int(round(float(fat)))
        except ValueError:
            fat = None
    else:
        fat = None
    return fat
def get_wprm_sugar(soup):
    sugar_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-sugar')
    try:
        sugar_2 = sugar_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        sugar_2 = None
    if sugar_2:
        sugar = sugar_2.get_text()
        try:
            sugar = int(round(float(sugar)))
        except ValueError:
            sugar = None
    else:
        sugar = None
    return sugar
def get_wprm_cholesterol(soup):
    cholesterol_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-cholesterol')
    try:
        cholesterol_2 = cholesterol_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        cholesterol_2 = None
    if cholesterol_2:
        cholesterol = cholesterol_2.get_text()
        try:
            cholesterol = int(round(float(cholesterol)))
        except ValueError:
            cholesterol = None
    else:
        cholesterol = None
    return cholesterol
def get_wprm_sodium(soup):
    sodium_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-sodium')
    try:
        sodium_2 = sodium_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        sodium_2 = None
    if sodium_2:
        sodium = sodium_2.get_text()
        try:
            sodium = int(round(float(sodium)))
        except ValueError:
            sodium = None
    else:
        sodium = None
    return sodium
def get_wprm_fiber(soup):
    fiber_1 = soup.find('span',class_='wprm-nutrition-label-text-nutrition-container-fiber')
    try:
        fiber_2 = fiber_1.find('span',class_='wprm-nutrition-label-text-nutrition-value')
    except:
        fiber_2 = None
    if fiber_2:
        fiber = fiber_2.get_text()
        try:
            fiber = int(round(float(fiber)))
        except ValueError:
            fiber = None
    else:
        fiber = None
    return fiber
def get_wprm_preptime(soup):
    preptime_m = soup.find('span',class_='wprm-recipe-details wprm-recipe-details-minutes wprm-recipe-prep_time wprm-recipe-prep_time-minutes')
    preptime_h = soup.find('span',class_='wprm-recipe-details wprm-recipe-details-hours wprm-recipe-prep_time wprm-recipe-prep_time-hours')
    if preptime_m or preptime_h:
        if preptime_m:
            pt_m = preptime_m.contents[0]
            pt_m = int(pt_m)
        else:
            pt_m = 0
        if preptime_h:
            pt_h = preptime_h.contents[0]
            pt_h = int(pt_h)
        else:
            pt_h = 0
        preptime = pt_m + (pt_h * 60)
    else:
        preptime = ''
    return preptime
def get_wprm_cooktime(soup):
    cooktime_m = soup.find('span',class_='wprm-recipe-details wprm-recipe-details-minutes wprm-recipe-cook_time wprm-recipe-cook_time-minutes')
    cooktime_h = soup.find('span',class_='wprm-recipe-details wprm-recipe-details-hours wprm-recipe-cook_time wprm-recipe-cook_time-hours')
    if cooktime_m or cooktime_h:
        if cooktime_m:
            ct_m = cooktime_m.contents[0]
            ct_m = int(ct_m)
        else:
            ct_m = 0
        if cooktime_h:
            ct_h = cooktime_h.contents[0]
            ct_h = int(ct_h)
        else:
            ct_h = 0
        cooktime = ct_m + (ct_h * 60)
    else:
        cooktime = ''
    return cooktime
def get_wprm_totaltime(soup):
    totaltime_m = soup.find('span',class_='wprm-recipe-details wprm-recipe-details-minutes wprm-recipe-total_time wprm-recipe-total_time-minutes')
    totaltime_h = soup.find('span',class_='wprm-recipe-details wprm-recipe-details-hours wprm-recipe-total_time wprm-recipe-total_time-hours')
    if totaltime_m or totaltime_h:
        if totaltime_m:
            tt_m = totaltime_m.contents[0]
            tt_m = int(tt_m)
        else:
            tt_m = 0
        if totaltime_h:
            tt_h = totaltime_h.contents[0]
            tt_h = int(tt_h)
        else:
            tt_h = 0
        totaltime = tt_m + (tt_h * 60)
    else:
        totaltime = ''
    return totaltime
def get_wprm_description(soup):
    description_1 = soup.find('div',class_='wprm-recipe-summary wprm-block-text-normal')
    if description_1:
        description = description_1.text
    else:
        description = ''
    return description
def get_wprm_ingredients(soup):
    ingredients = []
    ingredients_1 = soup.find('div',class_='wprm-recipe-ingredients-container')
    if ingredients_1:
        ingredients_2 = ingredients_1.find_all('li',class_='wprm-recipe-ingredient')
        for ingredient in ingredients_2:
            ingred = ingredient.text
            ingred = ingred.replace("\n"," ")
            ingred = ingred.replace("▢","")
            ingred = ingred.strip()
            ingredients.append(ingred)
    return ingredients
def get_wprm_instructions(soup):
    instructions = []
    instructions_1 = soup.find('div',class_='wprm-recipe-instructions-container')
    if instructions_1:
        instructions_2 = instructions_1.find_all('div',class_='wprm-recipe-instruction-group')
        for group in instructions_2:
            instructions_h4 = group.find('h4')
            if instructions_h4:
                content = str(instructions_h4.contents[0])
                try:
                    content = content.replace("<strong>","")
                    content = content.replace("</strong>","")
                except:
                    pass
                instructions.append(content)
            inst_steps = group.find_all('div',class_='wprm-recipe-instruction-text')
            for step in inst_steps:
                inst_step = str(step.text)
                try:
                    inst_step = inst_step.replace("<strong>","")
                    inst_step = inst_step.replace("</strong>","")
                except:
                    pass
                instructions.append(inst_step)
    return instructions

class ExploreFetchError(Exception):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.code = code
        self.status = status

def fetch_explore_page(get_page, url, **kwargs):
    try:
        page = get_page(url, timeout=16, **kwargs)
    except CloudflareCode1020 as error:
        raise ExploreFetchError("blocked_by_cloudflare") from error
    except CloudflareException as error:
        raise ExploreFetchError("cloudflare_challenge") from error
    except requests.exceptions.Timeout as error:
        raise ExploreFetchError("source_timeout") from error
    except requests.exceptions.ConnectionError as error:
        raise ExploreFetchError("source_connection_error") from error
    except requests.exceptions.RequestException as error:
        raise ExploreFetchError("source_request_error") from error
    status = page.status_code
    cf_error = page.headers.get("cf-error-type", "").strip()
    if page.headers.get("cf-mitigated", "").strip().lower() == "challenge":
        raise ExploreFetchError("cloudflare_challenge", status)
    if status == 429 or cf_error == "1015":
        raise ExploreFetchError("source_rate_limited", status)
    if status == 403:
        text = BeautifulSoup(page.text, "html.parser").get_text(" ", strip=True).lower()
        if (
            cf_error == "1020"
            or ("error 1020" in text and "access denied" in text)
            or ("sorry, you have been blocked" in text and "cloudflare ray id" in text)
        ):
            raise ExploreFetchError("blocked_by_cloudflare", status)
    if status in (401, 403):
        raise ExploreFetchError("source_access_denied", status)
    if status in (404, 410):
        raise ExploreFetchError("source_not_found", status)
    if 500 <= status < 600:
        raise ExploreFetchError("source_server_error", status)
    if status >= 400:
        raise ExploreFetchError("source_http_error", status)
    return page

@bp.route('/explore/recipe/<rec_group>/<recnum>', methods=['GET', 'POST'])
@limiter.limit(Config.DEFAULT_RATE_LIMIT)
def exploreRecipeDetail(rec_group, recnum):
    try:
        rec_num = int(recnum)
    except:
        rec_num = 0
    if rec_group == "all":
        file_path = app.root_path + '/static/explore-all-randomized.txt'
    elif rec_group == "30-minute":
        file_path = app.root_path + '/static/explore-30minute-randomized.txt'
    elif rec_group == "air-fryer":
        file_path = app.root_path + '/static/explore-airfryer-randomized.txt'
    elif rec_group == "beef":
        file_path = app.root_path + '/static/explore-beef-randomized.txt'
    elif rec_group == "breakfast":
        file_path = app.root_path + '/static/explore-breakfast-randomized.txt'
    elif rec_group == "chicken":
        file_path = app.root_path + '/static/explore-chicken-randomized.txt'
    elif rec_group == "dessert":
        file_path = app.root_path + '/static/explore-dessert-randomized.txt'
    elif rec_group == "dinner":
        file_path = app.root_path + '/static/explore-dinner-randomized.txt'
    elif rec_group == "drinks":
        file_path = app.root_path + '/static/explore-drinks-randomized.txt'
    elif rec_group == "low-carb":
        file_path = app.root_path + '/static/explore-lowcarb-randomized.txt'
    elif rec_group == "lunch":
        file_path = app.root_path + '/static/explore-lunch-randomized.txt'
    elif rec_group == "salads":
        file_path = app.root_path + '/static/explore-salads-randomized.txt'
    elif rec_group == "seafood":
        file_path = app.root_path + '/static/explore-seafood-randomized.txt'
    elif rec_group == "slow-cooker":
        file_path = app.root_path + '/static/explore-slowcooker-randomized.txt'
    elif rec_group == "snacks":
        file_path = app.root_path + '/static/explore-snacks-randomized.txt'
    elif rec_group == "soup":
        file_path = app.root_path + '/static/explore-soup-randomized.txt'
    elif rec_group == "vegetarian":
        file_path = app.root_path + '/static/explore-vegetarian-randomized.txt'
    elif rec_group == "australia":
        file_path = app.root_path + '/static/explore-australia-randomized.txt'
    elif rec_group == "austria":
        file_path = app.root_path + '/static/explore-austria-randomized.txt'
    elif rec_group == "belgium":
        file_path = app.root_path + '/static/explore-belgium-randomized.txt'
    elif rec_group == "canada":
        file_path = app.root_path + '/static/explore-canada-randomized.txt'
    elif rec_group == "denmark":
        file_path = app.root_path + '/static/explore-denmark-randomized.txt'
    elif rec_group == "france":
        file_path = app.root_path + '/static/explore-france-randomized.txt'
    elif rec_group == "germany":
        file_path = app.root_path + '/static/explore-germany-randomized.txt'
    elif rec_group == "greece":
        file_path = app.root_path + '/static/explore-greece-randomized.txt'
    elif rec_group == "india":
        file_path = app.root_path + '/static/explore-india-randomized.txt'
    elif rec_group == "ireland":
        file_path = app.root_path + '/static/explore-ireland-randomized.txt'
    elif rec_group == "italy":
        file_path = app.root_path + '/static/explore-italy-randomized.txt'
    elif rec_group == "japan":
        file_path = app.root_path + '/static/explore-japan-randomized.txt'
    elif rec_group == "netherlands":
        file_path = app.root_path + '/static/explore-netherlands-randomized.txt'
    elif rec_group == "philippines":
        file_path = app.root_path + '/static/explore-philippines-randomized.txt'
    elif rec_group == "poland":
        file_path = app.root_path + '/static/explore-poland-randomized.txt'
    elif rec_group == "spain":
        file_path = app.root_path + '/static/explore-spain-randomized.txt'
    elif rec_group == "sweden":
        file_path = app.root_path + '/static/explore-sweden-randomized.txt'
    elif rec_group == "switzerland":
        file_path = app.root_path + '/static/explore-switzerland-randomized.txt'
    elif rec_group == "unitedkingdom":
        file_path = app.root_path + '/static/explore-unitedkingdom-randomized.txt'
    elif rec_group == "unitedstates":
        file_path = app.root_path + '/static/explore-unitedstates-randomized.txt'
    else:
        file_path = app.root_path + '/static/explore-blank.txt'
    rec_url = ''
    rec_title = ''
    if rec_num > 0:
        target_line = None
        with open(file_path, 'r', encoding='utf-8') as readfile:
            for current_num, line in enumerate(readfile, start=1):
                if current_num == rec_num:
                    target_line = line
                    break
        if target_line:
            rec_line = target_line.split(';', 2)
            if len(rec_line) >= 2:
                rec_url = rec_line[0]
                rec_title = rec_line[1].rstrip()
    # List of wprm sites that can be parsed using get_wprm functions, checked with elif statement below
    wprm_sites = ["wellplated.com", "fedandfit.com", "damndelicious.net", "recipetineats.com", "skinnytaste.com",
        "therecipecritic.com", "spendwithpennies.com", "bellyfull.net", "iheartnaptime.net", "daringgourmet.com",
        "lifemadesweeter.com", "iambaker.net", "tastesoflizzyt.com", "thebestblogrecipes.com",
        "favfamilyrecipes.com", "feelgoodfoodie.net", "vegrecipesofindia.com", "theseasonedmom.com",
        "keviniscooking.com", "isabeleats.com", "bakerbynature.com", "minimalistbaker.com",
        "dinneratthezoo.com", "lecremedelacrumb.com", "gonnawantseconds.com", "lilluna.com", "joyfoodsunshine.com",
        "paleorunningmomma.com", "themediterraneandish.com", "deliciousasitlooks.com", "thestayathomechef.com",
        "barefeetinthekitchen.com", "addapinch.com", "thecafesucrefarine.com", "iamhomesteader.com",
        "handletheheat.com", "sipandfeast.com", "askchefdennis.com", "noracooks.com", "greedygirlgourmet.com",
        "thereciperebel.com"]
    page = None
    preptime = ''
    cooktime = ''
    totaltime = ''
    description = ''
    photo = ''
    servings = None
    calories = None
    carbs = None
    protein = None
    fat = None
    sugar = None
    cholesterol = None
    sodium = None
    fiber = None
    ingredients = []
    instructions = []
    recipe_error_code = None

    try:
        # Site specific parsing
        if "cookinglsl.com" in rec_url:
            page = fetch_explore_page(requests.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('div',class_='wprm-recipe-image')
            photo_2 = photo_1.find('img')
            photo = photo_2['data-lazy-src']
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('span',class_='wprm-recipe-servings-adjustable-tooltip')
            if servings_1:
                servings = servings_1.get_text()
                try:
                    servings = int(servings)
                except ValueError:
                    servings = None
            else:
                servings = None
            # Assign Nutrition Facts to integer variables if listed on page
            calories = get_wprm_calories(soup)
            carbs = get_wprm_carbs(soup)
            protein = get_wprm_protein(soup)
            fat = get_wprm_fat(soup)
            sugar = get_wprm_sugar(soup)
            cholesterol = get_wprm_cholesterol(soup)
            sodium = get_wprm_sodium(soup)
            fiber = get_wprm_fiber(soup)
            # Extract prep time, cook time, total time
            preptime = get_wprm_preptime(soup)
            cooktime = get_wprm_cooktime(soup)
            totaltime = get_wprm_totaltime(soup)
            description = get_wprm_description(soup)
            ingredients = get_wprm_ingredients(soup)
            instructions = get_wprm_instructions(soup)
        elif "lanascooking.com" in rec_url:
            page = fetch_explore_page(requests.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('img',class_='attachment-full size-full wp-post-image perfmatters-lazy')
            if photo_1:
                photo = photo_1['data-src']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings = get_wprm_servings(soup)
            # Assign Nutrition Facts to integer variables if listed on page
            calories = get_wprm_calories(soup)
            carbs = get_wprm_carbs(soup)
            protein = get_wprm_protein(soup)
            fat = get_wprm_fat(soup)
            sugar = get_wprm_sugar(soup)
            cholesterol = get_wprm_cholesterol(soup)
            sodium = get_wprm_sodium(soup)
            fiber = get_wprm_fiber(soup)
            # Extract prep time, cook time, total time
            preptime = get_wprm_preptime(soup)
            cooktime = get_wprm_cooktime(soup)
            totaltime = get_wprm_totaltime(soup)
            description_1 = soup.find('meta',attrs={"property": "og:description"})
            if description_1:
                description = description_1['content']
            else:
                description = ''
            ingredients = get_wprm_ingredients(soup)
            instructions = get_wprm_instructions(soup)
        elif "justapinch.com" in rec_url:
            page = fetch_explore_page(requests.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('div',class_='photo-aspect-container')
            if photo_1:
                photo_2 = photo_1.find('img')
                photo = photo_2['src']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('span', class_='small text-uppercase', string='yield')
            if servings_1:
                servings_2 = servings_1.find_next_siblings('span')
                servings_3 = servings_2[0].text
                servings = servings_3.replace(' serving(s)', '').replace('serving', '').strip()
                try:
                    servings = int(servings)
                except ValueError:
                    servings = None
            else:
                servings = None
            # This site does not list Nutrition Facts so assign None to each variable
            calories = None
            carbs = None
            protein = None
            fat = None
            sugar = None
            cholesterol = None
            sodium = None
            fiber = None
            preptime_1 = soup.find('span', string='prep time')
            if preptime_1:
                try:
                    preptime_2 = preptime_1.find_next_siblings('span')
                    preptime_3 = preptime_2[0].text
                    if "Hr" in preptime_3:
                        pt_h = preptime_3[0]
                        pt_h = int(pt_h)
                        if "Min" in preptime_3:
                            pt_mins = re.search('Hr (.*)Min', preptime_3)
                            pt_m = pt_mins.group(1)
                            pt_m = int(pt_m)
                        else:
                            pt_m = 0
                    else:
                        pt_h = 0
                        pt_m = preptime_3.replace(" Min","")
                        pt_m = int(pt_m)
                    preptime = pt_m + (pt_h * 60)
                except:
                    preptime = ''
            else:
                preptime = ''
            cooktime_1 = soup.find('span', string='cook time')
            if cooktime_1:
                try:
                    cooktime_2 = cooktime_1.find_next_siblings('span')
                    cooktime_3 = cooktime_2[0].text
                    if "Hr" in cooktime_3:
                        ct_h = cooktime_3[0]
                        ct_h = int(ct_h)
                        if "Min" in cooktime_3:
                            ct_mins = re.search('Hr (.*)Min', cooktime_3)
                            ct_m = ct_mins.group(1)
                            ct_m = int(ct_m)
                        else:
                            ct_m = 0
                    else:
                        ct_h = 0
                        ct_m = cooktime_3.replace(" Min","")
                        ct_m = int(ct_m)
                    cooktime = ct_m + (ct_h * 60)
                except:
                    cooktime = ''
            else:
                cooktime = ''
            if preptime and cooktime:
                totaltime = preptime + cooktime
            else:
                totaltime = ''
            description_1 = soup.find('div', {'id': 'recipe-notes'})
            if description_1:
                description = description_1.text
            else:
                description = ''
            ingredients = []
            ingredients_1 = soup.find('ul', {'id': 'recipe-ingredients-list'})
            if ingredients_1:
                ingredients_2 = soup.find_all('li',class_='x-checkable')
                for ingredient in ingredients_2:
                    ing_amount_1 = ingredient.find('div',class_='text-blue-ribbon text-wrap text-right font-weight-bold mr-2')
                    ing_amount = ing_amount_1.text
                    ing_amount = ing_amount.strip()
                    ing_item_1 = ingredient.find('div',class_='ml-1')
                    ing_item = ing_item_1.text
                    ingred = ing_amount + ' ' + ing_item
                    ingred = ingred.strip()
                    ingredients.append(ingred)
            instructions = []
            instructions_1 = soup.find('ul', {'id': 'recipe-preparation'})
            if instructions_1:
                instructions_2 = soup.find_all('div',class_='card-body p-0 py-1')
                for instruction in instructions_2:
                    instr_1 = instruction.find('div',class_='flex-fill recipe-direction rcp-ugc-block')
                    instr = instr_1.text
                    instr = instr.strip()
                    instructions.append(instr)
        elif "pinchofyum.com" in rec_url:
            page = fetch_explore_page(requests.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('span',class_='tasty-recipes-yeild')
            if servings_1:
                servings_2 = servings_1.find('span', attrs={'data-amount': True})
                servings = servings_2[0].text
                try:
                    servings = int(servings)
                except ValueError:
                    servings = None
            else:
                servings = None
            # This site does list Nutrition Facts as float (not int) with units in same span
            # Too difficult to extract, so pass for this site
            calories = None
            carbs = None
            protein = None
            fat = None
            sugar = None
            cholesterol = None
            sodium = None
            fiber = None
            # Extract prep time, cook time, total time
            preptime_1 = soup.find('span', class_='tasty-recipes-prep-time')
            if preptime_1:
                preptime_2 = preptime_1.text
                # Extract all numbers
                preptime_3 = re.findall(r'\d+', preptime_2)
                try:
                    preptime = int(preptime_3[0])
                except:
                    preptime = ''
            else:
                preptime = ''
            cooktime_1 = soup.find('span', class_='tasty-recipes-cook-time')
            if cooktime_1:
                cooktime_2 = cooktime_1.text
                # Extract all numbers
                cooktime_3 = re.findall(r'\d+', cooktime_2)
                try:
                    cooktime = int(cooktime_3[0])
                except:
                    cooktime = ''
            else:
                cooktime = ''
            if preptime and cooktime:
                totaltime = preptime + cooktime
            else:
                totaltime = ''
            # Extract description
            description_1 = soup.find('meta',attrs={"name": "description"})
            if description_1:
                description = description_1['content']
            else:
                description = ''
            # Extract ingredients and instructions
            ingredients = []
            ingredients_1 = soup.find_all('li',attrs={'data-tr-ingredient-checkbox': True})
            if ingredients_1:
                for ingredient in ingredients_1:
                    ingred = ingredient.text
                    ingred = ingred.strip()
                    ingredients.append(ingred)
            instructions = []
            instructions_1 = soup.find('div',class_='tasty-recipes-instructions')
            if instructions_1:
                instructions_2 = instructions_1.find_all('li')
                for instruction in instructions_2:
                    instr = instruction.text
                    instr = instr.strip()
                    instructions.append(instr)
        elif "tasty.co" in rec_url:
            page = fetch_explore_page(requests.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('p',class_='servings-display')
            if servings_1:
                servings = servings_1.text
                servings = servings.replace('for', '').replace('servings', '').replace('serving', '').replace(' ', '').strip()
                try:
                    servings = int(servings)
                except ValueError:
                    servings = None
            else:
                servings = None
            # This site does not list Nutrition Facts so assign None to each variable
            calories = None
            carbs = None
            protein = None
            fat = None
            sugar = None
            cholesterol = None
            sodium = None
            fiber = None
            # Almost all recipes don't have times so pass on extracting
            preptime = ''
            cooktime = ''
            totaltime = ''
            # Extract description
            description_1 = soup.find('meta',attrs={"name": "description"})
            if description_1:
                description = description_1['content']
                description = description[:500]
                description = description.replace('&#x27;', '')
            else:
                description = ''
            # Extract ingredients and instructions
            ingredients = []
            ingredients_1 = soup.find('div',class_='ingredients__section')
            if ingredients_1:
                ingredients_2 = ingredients_1.find_all('li',class_='ingredient')
                for ingredient in ingredients_2:
                    ingred = ingredient.text
                    ingred = ingred.strip()
                    ingredients.append(ingred)
            instructions = []
            instructions_1 = soup.find('ol',class_='prep-steps')
            if instructions_1:
                instructions_2 = instructions_1.find_all('li')
                for instruction in instructions_2:
                    instr = instruction.text
                    instr = instr.strip()
                    instructions.append(instr)
        elif "food52.com" in rec_url:
            page = fetch_explore_page(requests.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('span',class_='recipe__details-heading', text='Serves')
            if servings_1:
                servings = servings_1.parent
                servings = servings.text
                servings = servings.replace('Serves', '').replace(' ', '').strip()
                servings = re.match(r'\d+', servings)
                servings = servings.group() if servings else None
                try:
                    servings = int(servings)
                except:
                    servings = None
            else:
                servings = None
            # This site does not list Nutrition Facts so assign None to each variable
            calories = None
            carbs = None
            protein = None
            fat = None
            sugar = None
            cholesterol = None
            sodium = None
            fiber = None
            # Extract prep time, cook time, total time
            preptime_1 = soup.find('span',class_='recipe__details-heading', text='Prep time')
            if preptime_1:
                preptime = preptime_1.parent
                preptime = preptime.text
                preptime = preptime.replace('Prep time', '').replace('minutes', '').replace('minute', '').replace(' ', '').strip()
                preptime = re.match(r'\d+', preptime)
                preptime = preptime.group() if preptime else None
                try:
                    preptime = int(preptime)
                except:
                    preptime = ''
            else:
                preptime = ''
            cooktime_1 = soup.find('span',class_='recipe__details-heading', text='Cook time')
            if cooktime_1:
                cooktime = cooktime_1.parent
                cooktime = cooktime.text
                cooktime = cooktime.replace('Cook time', '').replace('minutes', '').replace('minute', '').replace(' ', '').strip()
                cooktime = re.match(r'\d+', cooktime)
                cooktime = cooktime.group() if cooktime else None
                try:
                    cooktime = int(cooktime)
                except:
                    cooktime = ''
            else:
                cooktime = ''
            if preptime and cooktime:
                totaltime = preptime + cooktime
            else:
                totaltime = ''
            # Extract description
            description_1 = soup.find('meta',attrs={"name": "description"})
            if description_1:
                description = description_1['content']
                description = description[:500]
            else:
                description = ''
            # Extract ingredients and instructions
            ingredients = []
            ingredients_1 = soup.find('div',class_='recipe__list--ingredients')
            if ingredients_1:
                ingredients_2 = ingredients_1.find_all('li')
                for ingredient in ingredients_2:
                    ingred = ingredient.text
                    ingred = ingred.replace('\n\n', ' ').replace('\n', ' ')
                    ingred = ingred.strip()
                    ingredients.append(ingred)
            instructions = []
            instructions_1 = soup.find('div',class_='recipe__list--steps')
            if instructions_1:
                instructions_2 = instructions_1.find_all('li',class_='recipe__list-step')
                for instruction in instructions_2:
                    instr = instruction.text
                    instr = instr.strip()
                    instructions.append(instr)
        elif "tasteofhome.com" in rec_url:
            headers = {
                'User-Agent': UserAgent().random,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            page = fetch_explore_page(requests.get, rec_url, headers=headers)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('div',class_='makes')
            if servings_1:
                servings = servings_1.find('p')
                servings = servings.text
                servings = servings.replace('servings', '').replace('serving', '').replace(' ', '').strip()
                try:
                    servings = int(servings)
                except:
                    servings = None
            else:
                servings = None
            # Extract Nutrition Facts
            nutrition_1 = soup.find('div',class_='recipe-nutrition-facts')
            if nutrition_1:
                nutrition_1 = nutrition_1.text
                calories = re.search(r'(\d+) calories', nutrition_1)
                calories = calories.group(1) if calories else None
                try:
                    calories = int(calories)
                except:
                    calories = None
                carbs = re.search(r'(\d+)(?:g)? carbohydrate', nutrition_1)
                carbs = carbs.group(1) if carbs else None
                try:
                    carbs = int(carbs)
                except:
                    carbs = None
                protein = re.search(r'(\d+)(?:g)? protein', nutrition_1)
                protein = protein.group(1) if protein else None
                try:
                    protein = int(protein)
                except:
                    protein = None
                fat = re.search(r'(\d+)(?:g)? fat', nutrition_1)
                fat = fat.group(1) if fat else None
                try:
                    fat = int(fat)
                except:
                    fat = None
                sugar = re.search(r'(\d+)(?:g)? sugars', nutrition_1)
                sugar = sugar.group(1) if sugar else None
                try:
                    sugar = int(sugar)
                except:
                    sugar = None
                cholesterol = re.search(r'(\d+)(?:mg)? cholesterol', nutrition_1)
                cholesterol = cholesterol.group(1) if cholesterol else None
                try:
                    cholesterol = int(cholesterol)
                except:
                    cholesterol = None
                sodium = re.search(r'(\d+)(?:mg)? sodium', nutrition_1)
                sodium = sodium.group(1) if sodium else None
                try:
                    sodium = int(sodium)
                except:
                    sodium = None
                fiber = re.search(r'(\d+)(?:g)? fiber', nutrition_1)
                fiber = fiber.group(1) if fiber else None
                try:
                    fiber = int(fiber)
                except:
                    fiber = None
            else:
                calories = None
                carbs = None
                protein = None
                fat = None
                sugar = None
                cholesterol = None
                sodium = None
                fiber = None
            # Only total time is listed and it is not consistent text, so pass on parsing times
            preptime = ''
            cooktime = ''
            totaltime = ''
            # Extract description
            description_1 = soup.find('div',class_='recipe-tagline__text')
            if description_1:
                description = description_1.text
                description = description[:500]
            else:
                description = ''
            # Extract ingredients and instructions
            ingredients = []
            ingredients_1 = soup.find('ul',class_='recipe-ingredients__list')
            if ingredients_1:
                ingredients_2 = ingredients_1.find_all('li')
                for ingredient in ingredients_2:
                    ingred = ingredient.text
                    ingred = ingred.strip()
                    ingredients.append(ingred)
            instructions = []
            instructions_1 = soup.find('ol',class_='recipe-directions__list')
            if instructions_1:
                instructions_2 = instructions_1.find_all('li')
                for instruction in instructions_2:
                    instr = instruction.text
                    instr = instr.strip()
                    instructions.append(instr)
        elif "taste.com.au" in rec_url:
            headers = {
                'User-Agent': UserAgent().random,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            page = fetch_explore_page(requests.get, rec_url, headers=headers)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings_1 = soup.find('li', text='Serves')
            if servings_1:
                servings = servings_1.find('span')
                servings = servings.text
                try:
                    servings = int(servings)
                except:
                    servings = None
            else:
                servings = None
            # This site does not list Nutrition Facts so assign None to each variable
            calories = None
            carbs = None
            protein = None
            fat = None
            sugar = None
            cholesterol = None
            sodium = None
            fiber = None
            # Times not extracted due to difficulty with finding lis with Beautiful Soup
            preptime = ''
            cooktime = ''
            totaltime = ''
            # Extract description
            try:
                description_1 = soup.find('div',class_='single-asset-description-block').find('div',class_='ellipsis-applied').find('p')
            except:
                try:
                    description_1 = soup.find('div',class_='single-asset-description-block').find('div',class_='read-more').find('p')
                except:
                    try:
                        description_1 = soup.find('div',class_='single-asset-description-block').find('div',class_='read-more')
                    except:
                        description_1 = None
            if description_1:
                description = description_1.text
                description = description[:500]
            else:
                description = ''
            # Extract ingredients and instructions
            ingredients = []
            ingredients_1 = soup.find('div',class_='recipe-ingredients-section')
            if ingredients_1:
                ingredients_2 = ingredients_1.find_all('div',class_='ingredient-description')
                for ingredient in ingredients_2:
                    ingred = ingredient.text
                    ingred = ingred.strip()
                    ingredients.append(ingred)
            instructions = []
            instructions_1 = soup.find('ul',class_='recipe-method-steps')
            if instructions_1:
                instructions_2 = instructions_1.find_all('div',class_='recipe-method-step-content')
                for instruction in instructions_2:
                    instr = instruction.text
                    instr = instr.strip()
                    instructions.append(instr)
        elif "damndelicious.net" in rec_url:
            scraper = cloudscraper.create_scraper()
            page = fetch_explore_page(scraper.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings = get_wprm_servings(soup)
            # Assign Nutrition Facts to integer variables if listed on page
            calories = get_wprm_calories(soup)
            carbs = get_wprm_carbs(soup)
            protein = get_wprm_protein(soup)
            fat = get_wprm_fat(soup)
            sugar = get_wprm_sugar(soup)
            cholesterol = get_wprm_cholesterol(soup)
            sodium = get_wprm_sodium(soup)
            fiber = get_wprm_fiber(soup)
            # Extract prep time, cook time, total time
            preptime = get_wprm_preptime(soup)
            cooktime = get_wprm_cooktime(soup)
            totaltime = get_wprm_totaltime(soup)
            # Extract description
            description = get_wprm_description(soup)
            # Extract ingredients and instructions
            ingredients = get_wprm_ingredients(soup)
            instructions = get_wprm_instructions(soup)
        elif "easypeasyfoodie.com" in rec_url:
            scraper = cloudscraper.create_scraper()
            page = fetch_explore_page(scraper.get, rec_url)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings = get_wprm_servings(soup)
            # Assign Nutrition Facts to integer variables if listed on page
            calories = get_wprm_calories(soup)
            carbs = get_wprm_carbs(soup)
            protein = get_wprm_protein(soup)
            fat = get_wprm_fat(soup)
            sugar = get_wprm_sugar(soup)
            cholesterol = get_wprm_cholesterol(soup)
            sodium = get_wprm_sodium(soup)
            fiber = get_wprm_fiber(soup)
            # Extract prep time, cook time, total time
            preptime = get_wprm_preptime(soup)
            cooktime = get_wprm_cooktime(soup)
            totaltime = get_wprm_totaltime(soup)
            # Extract description
            description = get_wprm_description(soup)
            # Extract ingredients and instructions
            ingredients = get_wprm_ingredients(soup)
            instructions = []
            # Find the main container for instructions
            instructions_container = soup.find('div', class_='wprm-recipe-instructions-container')
            if instructions_container:
                instruction_groups = instructions_container.find_all('div', class_='wprm-recipe-instruction-group')
                for group in instruction_groups:
                    # Find all instruction list items within the group
                    instruction_steps = group.find_all('li', class_='wprm-recipe-instruction')
                    for step in instruction_steps:
                        # Extract the instruction text
                        instruction_text = step.find('div', class_='wprm-recipe-instruction-text')
                        if instruction_text:
                            # If there are nested <span> tags, extract their text
                            span = instruction_text.find('span')
                            if span:
                                instructions.append(span.text.strip())
                            else:
                                instructions.append(instruction_text.text.strip())
        elif any(link in rec_url for link in wprm_sites):
            headers = {
                'User-Agent': UserAgent().random,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            page = fetch_explore_page(requests.get, rec_url, headers=headers)
            soup = BeautifulSoup(page.text, 'html.parser')
            photo_1 = soup.find('meta',attrs={"property": "og:image"})
            if photo_1:
                photo = photo_1['content']
            else:
                photo = ''
            # Assign Servings to integer variable if it is listed on page
            servings = get_wprm_servings(soup)
            # Assign Nutrition Facts to integer variables if listed on page
            calories = get_wprm_calories(soup)
            carbs = get_wprm_carbs(soup)
            protein = get_wprm_protein(soup)
            fat = get_wprm_fat(soup)
            sugar = get_wprm_sugar(soup)
            cholesterol = get_wprm_cholesterol(soup)
            sodium = get_wprm_sodium(soup)
            fiber = get_wprm_fiber(soup)
            # Extract prep time, cook time, total time
            preptime = get_wprm_preptime(soup)
            cooktime = get_wprm_cooktime(soup)
            totaltime = get_wprm_totaltime(soup)
            # Extract description
            description = get_wprm_description(soup)
            # Extract ingredients and instructions
            ingredients = get_wprm_ingredients(soup)
            instructions = get_wprm_instructions(soup)
        # If a website is not manually implemented above, will use recipe-scrapers
        # This is currently used by all country specific groups as well as explore-randomized-all
        else:
            page = None
            preptime = ''
            cooktime = ''
            totaltime = ''
            description = ''
            photo = ''
            servings = None
            calories = None
            carbs = None
            protein = None
            fat = None
            sugar = None
            cholesterol = None
            sodium = None
            fiber = None
            ingredients = []
            instructions = []
            headers = {
                'User-Agent': UserAgent().random,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            page = fetch_explore_page(requests.get, rec_url, headers=headers)
            scraper = scrape_html(page.text, org_url=page.url, supported_only=False)
            scraped = scraper.to_json()
			# Extraction
            preptime = scraped.get('prep_time') or ''
            cooktime = scraped.get('cook_time') or ''
            totaltime = scraped.get('total_time') or ''
            description = scraped.get('description') or ''
            photo = scraped.get('image') or ''
            # Converting what is returned by recipe-scrapers for yields to an integer
            raw_servings = scraped.get('yields')
            if raw_servings is not None:
                servings_match = re.search(
                    r'-?\d+(?:[.,]\d+)?',
                    str(raw_servings),
                )
                if servings_match:
                    try:
                        servings_number = servings_match.group(0).replace(',', '.')
                        servings = int(round(float(servings_number)))
                    except (TypeError, ValueError):
                        servings = None
            ingredients = scraped.get('ingredients') or []
            if isinstance(ingredients, str):
                ingredients = [
                    ingredient.strip()
                    for ingredient in ingredients.splitlines()
                    if ingredient.strip()
                ]
			# Instructions
            # Using instructions_list as the primary, fall back to instructions if necessary
            instructions = scraped.get('instructions_list') or []
            if isinstance(instructions, str):
                instructions = [
                    instruction.strip()
                    for instruction in instructions.splitlines()
                    if instruction.strip()
                ]
            if not instructions:
                raw_instructions = scraped.get('instructions') or ''
                instructions = [
                    instruction.strip()
                    for instruction in raw_instructions.splitlines()
                    if instruction.strip()
                ]
            # Nutrients 
			# This includes handling for units that recipe-scrapers returns
			# All nutrient values need to be converted to integers
            nutrients = scraped.get('nutrients') or {}
            nutrient_specs = {
                'calories': (('calories', 'calorieContent'), 'kcal'),
                'carbs': (('carbohydrateContent',), 'g'),
                'protein': (('proteinContent',), 'g'),
                'fat': (('fatContent',), 'g'),
                'sugar': (('sugarContent',), 'g'),
                'cholesterol': (('cholesterolContent',), 'mg'),
                'sodium': (('sodiumContent',), 'mg'),
                'fiber': (('fiberContent',), 'g'),
            }
            nutrition_values = {
                'calories': None,
                'carbs': None,
                'protein': None,
                'fat': None,
                'sugar': None,
                'cholesterol': None,
                'sodium': None,
                'fiber': None,
            }
            for nutrient_name, nutrient_spec in nutrient_specs.items():
                nutrient_keys, target_unit = nutrient_spec
                raw_value = None
                for nutrient_key in nutrient_keys:
                    if nutrients.get(nutrient_key) is not None:
                        raw_value = nutrients.get(nutrient_key)
                        break
                if raw_value is None:
                    continue
                value_text = str(raw_value).strip().lower()
                number_match = re.search(r'-?\d[\d.,]*', value_text)
                if not number_match:
                    continue
                number_text = number_match.group(0).rstrip('.,')
                # Some values such as thousands may include both commas and periods
                if ',' in number_text and '.' in number_text:
                    if number_text.rfind(',') > number_text.rfind('.'):
                        number_text = number_text.replace('.', '')
                        number_text = number_text.replace(',', '.')
                    else:
                        number_text = number_text.replace(',', '')
                elif ',' in number_text:
                    before_comma, after_comma = number_text.rsplit(',', 1)
                    if (
                        len(after_comma) == 3
                        and before_comma.lstrip('-') not in ('', '0')
                    ):
                        number_text = number_text.replace(',', '')
                    else:
                        number_text = number_text.replace(',', '.')
                try:
                    amount = float(number_text)
                except:
                    continue
                # Converting to the correct units
                normalized_unit_text = value_text.replace('μ', 'µ')
                if target_unit == 'g':
                    if 'mcg' in normalized_unit_text or 'µg' in normalized_unit_text:
                        amount /= 1_000_000
                    elif 'mg' in normalized_unit_text:
                        amount /= 1_000
                    elif 'kg' in normalized_unit_text:
                        amount *= 1_000
                elif target_unit == 'mg':
                    if 'mcg' in normalized_unit_text or 'µg' in normalized_unit_text:
                        amount /= 1_000
                    elif 'kg' in normalized_unit_text:
                        amount *= 1_000_000
                    elif re.search(r'\bg\b', normalized_unit_text):
                        amount *= 1_000
                elif target_unit == 'kcal':
                    if 'kj' in normalized_unit_text:
                        amount /= 4.184
                nutrition_values[nutrient_name] = int(round(amount))
            calories = nutrition_values['calories']
            carbs = nutrition_values['carbs']
            protein = nutrition_values['protein']
            fat = nutrition_values['fat']
            sugar = nutrition_values['sugar']
            cholesterol = nutrition_values['cholesterol']
            sodium = nutrition_values['sodium']
            fiber = nutrition_values['fiber']
    except ExploreFetchError as error:
        recipe_error_code = error.code
        app.logger.info(
            "Explore fetch failed: %s (upstream HTTP %s)",
            error.code,
            error.status,
        )
    except Exception:
        app.logger.exception("Explore recipe parsing failed")
        if not ingredients or not instructions:
            recipe_error_code = "recipe_parse_error"
    if recipe_error_code:
        ingredients = []
        instructions = []
        photo = ""
    elif not ingredients and not instructions:
        recipe_error_code = "missing_recipe_data"
    elif not ingredients:
        recipe_error_code = "missing_ingredients"
    elif not instructions:
        recipe_error_code = "missing_instructions"
    if calories or carbs or protein or fat or sugar or cholesterol or sodium or fiber:
        nutrition = True
    else:
        nutrition = False
    # Populate responsecode variable which is used with Explore Recipe Detail Debug template
    if page:
        responsecode = page
    else:
        responsecode = None
    # Load recipe photo server side, compress it, base64 encode it, and assign to "photo_server" variable
    # This avoids the issue of resource blocking when trying to load images client side (cross-site)
    if photo:
        try:
            headers = {
                'User-Agent': UserAgent().random,
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                'Accept-Language': 'en-US,en;q=0.5',
                'Accept-Encoding': 'gzip, deflate',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
            }
            image_response = requests.get(photo, headers=headers)
            image_response.raise_for_status()  # Raise an exception for non-2xx status codes
            image_data = image_response.content

            # Open the image data with Pillow to detect format
            image_opened = Image.open(io.BytesIO(image_data))

            # Determine image format
            image_format = image_opened.format

            # Compress the image
            compressed_image_buffer = io.BytesIO()
            image_opened.save(compressed_image_buffer, format=image_format, optimize=True, quality=70)
            compressed_image_data = compressed_image_buffer.getvalue()

            base64_image = base64.b64encode(compressed_image_data).decode('utf-8')
            if image_format == 'JPEG':
                photo_server = f"data:image/jpeg;base64,{base64_image}"
            elif image_format == 'PNG':
                photo_server = f"data:image/png;base64,{base64_image}"
            else:
                raise ValueError("Unsupported image format")
        except:
            photo_server = None
    else:
        photo_server = None
    form = EmptyForm()
    saved_recipe = None
    if current_user.is_authenticated and rec_url:
        saved_recipe = current_user.recipes.filter_by(url=rec_url).first()
    # Save recipe to My Recipes
    if current_user.is_authenticated and form.validate_on_submit():
        if saved_recipe is None:
            if ingredients and instructions:
                hex_valid = 0
                while hex_valid == 0:
                    hex_string = secrets.token_hex(4)
                    hex_exist = Recipe.query.filter_by(hex_id=hex_string).first()
                    if hex_exist is None:
                        hex_valid = 1
                if photo:
                    try:
                        test_photo_1 = Request(photo, headers={'User-Agent': 'Mozilla/5.0'})
                        test_photo_2 = urlopen(test_photo_1)
                        ext = test_photo_2.info()['Content-Type'].split("/")[-1]
                    except:
                        ext = None
                    if ext == 'jpeg':
                        file_extension = '.jpeg'
                    elif ext == 'jpg':
                        file_extension = '.jpg'
                    elif ext == 'png':
                        file_extension = '.png'
                    else:
                        file_extension = ''
                else:
                    file_extension = ''
                if photo and file_extension:
                    hex_valid2 = 0
                    while hex_valid2 == 0:
                        hex_string2 = secrets.token_hex(8)
                        hex_exist2 = Recipe.query.filter(Recipe.photo.contains(hex_string2)).first()
                        if hex_exist2 is None:
                            hex_valid2 = 1
                    i_photo = hex_string2 + file_extension
                    headers = {
                        'User-Agent': UserAgent().random,
                        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                        'Accept-Language': 'en-US,en;q=0.5',
                        'Accept-Encoding': 'gzip, deflate',
                        'Connection': 'keep-alive',
                        'Upgrade-Insecure-Requests': '1',
                    }
                    r = requests.get(photo, headers=headers)
                    with open(app.config['UPLOAD_FOLDER'] + '/' + i_photo, 'wb') as outfile:
                        outfile.write(r.content)
                    img = Image.open(app.config['UPLOAD_FOLDER'] + '/' + i_photo)
                    img_width, img_height = img.size
                    # Resize landscape photos
                    if img_width > img_height:
                        if img_width > 1500:
                            basewidth = 1500
                            wpercent = (basewidth/float(img.size[0]))
                            hsize = int((float(img.size[1])*float(wpercent)))
                            img = img.resize((basewidth,hsize), Image.Resampling.LANCZOS)
                    # Resize portrait photos
                    else:
                        if img_height > 1500:
                            baseheight = 1500
                            hpercent = (baseheight/float(img.size[1]))
                            wsize = int((float(img.size[0])*float(hpercent)))
                            img = img.resize((wsize,baseheight), Image.Resampling.LANCZOS)
                    img.save(app.config['UPLOAD_FOLDER'] + '/' + i_photo)
                else:
                    defaults = ['default01.png', 'default02.png', 'default03.png', 'default04.png', 'default05.png', 'default06.png', 'default07.png',
                        'default08.png', 'default09.png', 'default10.png', 'default11.png', 'default12.png', 'default13.png', 'default14.png',
                        'default15.png', 'default16.png', 'default17.png', 'default18.png', 'default19.png', 'default20.png', 'default21.png',
                        'default22.png', 'default23.png', 'default24.png', 'default25.png', 'default26.png', 'default27.png']
                    i_photo = random.choice(defaults)
                try:
                    preptime = int(preptime)
                except:
                    preptime = None
                try:
                    cooktime = int(cooktime)
                except:
                    cooktime = None
                try:
                    totaltime = int(totaltime)
                except:
                    totaltime = None
                i_description = description[:500]
                i_ingredients = ''
                for i in ingredients:
                    i_ingredients = i_ingredients + i + '\n'
                i_ingredients = i_ingredients.strip()
                i_ingredients = i_ingredients[:6600]
                i_instructions = ''
                for i in instructions:
                    i_instructions = i_instructions + i + '\n'
                i_instructions = i_instructions.strip()
                i_instructions = i_instructions[:2200]
                recipe = Recipe(hex_id=hex_string, title=rec_title, category='Miscellaneous', photo=i_photo, description=i_description, url=rec_url,
                    servings=servings, prep_time=preptime, cook_time=cooktime, total_time=totaltime, ingredients=i_ingredients, 
                    instructions=i_instructions, favorite=0, public=0, user_id=current_user.id)
                db.session.add(recipe)
                db.session.commit()
                if calories or carbs or protein or fat or sugar or cholesterol or sodium or fiber:
                    curr_recipe = Recipe.query.filter_by(hex_id=hex_string).first()
                    new_nutrition = NutritionalInfo(recipe_id=curr_recipe.id, user_id=current_user.id, calories=calories, 
                        carbs=carbs, protein=protein, fat=fat, sugar=sugar, cholesterol=cholesterol, sodium=sodium, fiber=fiber)
                    db.session.add(new_nutrition)
                    db.session.commit()
                saved_recipe = recipe
                flash(_('The recipe has been saved to My Recipes.'))
            else:
                flash(_('The recipe is missing ingredients or instructions and cannot be imported.'))
        else:
            flash('Error: ' + _('This recipe is already saved in My Recipes.'))
    return render_template('explore-recipe-detail.html', title=_('Explore Recipe Detail'),
        mdescription=_('View the details for the selected Explore page recipe.'),
        rec_url=rec_url, rec_title=rec_title, preptime=preptime, cooktime=cooktime, totaltime=totaltime, description=description,
        photo=photo, ingredients=ingredients, instructions=instructions, form=form, calories=calories, carbs=carbs,
        protein=protein, fat=fat, sugar=sugar, cholesterol=cholesterol, sodium=sodium, fiber=fiber, nutrition=nutrition,
        servings=servings, photo_server=photo_server, responsecode=responsecode, saved_recipe=saved_recipe, recipe_error_code=recipe_error_code)

# The function is used by explorePrintRecipe and exploreGeneratePDF routes
# to transform variables from None to empty string if data not provided
def none_to_empty(val):
    if val is None or val == 'None':
        return ''
    return val

# Displays a print-friendly version of explore page
@bp.route('/explore/recipe/print', methods=['GET', 'POST'])
@limiter.limit(Config.PDF_RATE_LIMIT)
def explorePrintRecipe():
    if request.method == 'GET':
        # If someone visits directly (no POST data), just show an error in the template
        return render_template('explore-print.html', error=True), 400
    if request.content_length is None:
        abort(413)
    if request.content_length > Config.PDF_MAX_REQUEST_SIZE:
        abort(413)
    # Handle POST data received, prepare for display on template
    rec_title = none_to_empty(request.form.get('rec_title', ''))
    description = none_to_empty(request.form.get('description', ''))
    preptime = none_to_empty(request.form.get('preptime', ''))
    cooktime = none_to_empty(request.form.get('cooktime', ''))
    totaltime = none_to_empty(request.form.get('totaltime', ''))
    servings = none_to_empty(request.form.get('servings', ''))
    rec_url = none_to_empty(request.form.get('rec_url', ''))
    raw_ingredients = request.form.get('ingredients', '')
    ingredientsdirty = raw_ingredients.split('\n')
    ingredients = []
    for item in ingredientsdirty:
        item = item.replace('\r', '').replace('\f', '').replace('\u2028', '').replace('\u2029', '')
        ingredients.append(item)
    raw_instructions = request.form.get('instructions', '')
    instructionsdirty = raw_instructions.split('\n')
    instructions = []
    for item in instructionsdirty:
        item = item.replace('\r', '').replace('\f', '').replace('\u2028', '').replace('\u2029', '')
        instructions.append(item)
    # Dictionary for nutrition details
    # This enables Nutrition Facts section of Explore Print template to remain same as print.html
    nutrition = {
        'calories': none_to_empty(request.form.get('calories', '')),
        'carbs': none_to_empty(request.form.get('carbs', '')),
        'protein': none_to_empty(request.form.get('protein', '')),
        'fat': none_to_empty(request.form.get('fat', '')),
        'sugar': none_to_empty(request.form.get('sugar', '')),
        'cholesterol': none_to_empty(request.form.get('cholesterol', '')),
        'sodium': none_to_empty(request.form.get('sodium', '')),
        'fiber': none_to_empty(request.form.get('fiber', ''))
    }
    return render_template('explore-print.html', title="Explore Print - " + (rec_title if rec_title else "Unknown"),
        rec_title=rec_title, description=description, preptime=preptime, cooktime=cooktime, totaltime=totaltime,
        servings=servings, rec_url=rec_url, ingredients=ingredients, instructions=instructions, nutrition=nutrition)

# Helpers used by exploreGeneratePDF
# Give PDF assets a fixed address so the request cannot change where they come from
# The PDF loader reads these files from app/static without making web requests
PDF_STATIC_URL = "https://tamari.pdf/static/"
def pdf_url_for(endpoint, **values):
    if endpoint == "static":
        return PDF_STATIC_URL + quote(values["filename"])
    return url_for(endpoint, **values)
class PDFAssetFetcher(URLFetcher):
    def fetch(self, url, headers=None):
        if not url.startswith(PDF_STATIC_URL):
            raise ValueError("PDFs can only load Tamari static assets")
        path = urlsplit(url).path
        filename = unquote(path.removeprefix("/static/"))
        if filename.startswith("/") or "\\" in filename or ":" in filename:
            raise ValueError("Invalid PDF asset path")
        static_folder = Path(app.static_folder).resolve()
        asset = (static_folder / filename).resolve()
        # Make sure the file is still inside app/static after following any links
        if not asset.is_relative_to(static_folder) or not asset.is_file():
            raise ValueError("Invalid PDF asset path")
        content_type = guess_type(str(asset))[0] or "application/octet-stream"
        return URLFetcherResponse(
            url, asset.read_bytes(), {"Content-Type": content_type}
        )

@bp.route("/explore/recipe/pdf", methods=['GET', 'POST'])
@limiter.limit(Config.PDF_RATE_LIMIT)
def exploreGeneratePDF():
    if request.method == 'GET':
        return "Invalid access: PDF generation requires POST data.", 400
    if request.content_length is None:
        abort(413)
    if request.content_length > Config.PDF_MAX_REQUEST_SIZE:
        abort(413)
    # Handle POST data received, prepare for display on template
    rec_title = none_to_empty(request.form.get('rec_title', ''))
    description = none_to_empty(request.form.get('description', ''))
    preptime = none_to_empty(request.form.get('preptime', ''))
    cooktime = none_to_empty(request.form.get('cooktime', ''))
    totaltime = none_to_empty(request.form.get('totaltime', ''))
    servings = none_to_empty(request.form.get('servings', ''))
    rec_url = none_to_empty(request.form.get('rec_url', ''))
    raw_ingredients = none_to_empty(request.form.get('ingredients', ''))
    ingredientsdirty = raw_ingredients.split('\n')
    # Remove all kinds of line breaks from ingredients
    ingredients = []
    for item in ingredientsdirty:
        item = item.replace('\r', '').replace('\f', '').replace('\u2028', '').replace('\u2029', '')
        ingredients.append(item)

    raw_instructions = request.form.get('instructions', '')
    instructionsdirty = raw_instructions.split('\n')
    # Remove all kinds of line breaks from instructions
    instructions = []
    for item in instructionsdirty:
        item = item.replace('\r', '').replace('\f', '').replace('\u2028', '').replace('\u2029', '')
        instructions.append(item)
    nutrition = {
        'calories': none_to_empty(request.form.get('calories', '')),
        'carbs': none_to_empty(request.form.get('carbs', '')),
        'protein': none_to_empty(request.form.get('protein', '')),
        'fat': none_to_empty(request.form.get('fat', '')),
        'sugar': none_to_empty(request.form.get('sugar', '')),
        'cholesterol': none_to_empty(request.form.get('cholesterol', '')),
        'sodium': none_to_empty(request.form.get('sodium', '')),
        'fiber': none_to_empty(request.form.get('fiber', ''))
    }
    # Render it with the same template used for printing
    html_str = render_template('explore-print.html', title="Explore Print - " + (rec_title if rec_title else "Unknown"),
        rec_title=rec_title, description=description, preptime=preptime, cooktime=cooktime, totaltime=totaltime,
        servings=servings, rec_url=rec_url, ingredients=ingredients, instructions=instructions,
        nutrition=nutrition, url_for=pdf_url_for)
    # Convert the HTML to PDF using WeasyPrint
    pdf = HTML(string=html_str, url_fetcher=PDFAssetFetcher()).write_pdf()
    # Return PDF as a download
    response = make_response(pdf)
    response.headers["Content-Type"] = "application/pdf"
    response.headers["Content-Disposition"] = "attachment; filename=explore-recipe.pdf"
    return response
