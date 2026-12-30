# Quantified Self
- [What is Quantified Self?](#what-is-quantified-self-)
- [Why am I doing this?](#why-am-i-doing-this)
- [Data collected](#data-collected)
- [Architecture](#architecture)

## What is Quantified Self?

The quantified self is the use of self-measurement tools and technologies with the aim of improving one's self knowledge. Data can be acquired through several means including:
- Smart watches
- Sleep trackers
- Fitness apps
- Mood trackers
- HR monitors

For a more detailed introduction to quantified self, you can check the following sources:
- [Wikipedia: Quantified Self](https://en.wikipedia.org/wiki/Quantified_self)
- [quantifiedself.com](https://quantifiedself.com/)
- [How Is Felix](https://howisfelix.today/?)

## Why am I doing this?
This project has multiple goals:
- Experiment quantified self.
- Reclaim ownership of my personal data.
- Develop skills in cloud technologies (GCP) and web apps (streamlit).

# Data collected
Data come from various sources. Ticked boxes correspond to data that can already be accessed (collectors developped).
## Health data
### Google Fit: step history from 2019 until switched to Garmin
- [x] Steps
### Garmin: Venu 2 Plus since Aug 2022
- [x] Steps
- [x] Stress
- [X] Heart Rate
- [ ] Respiration
- [ ] Activities
- [x] Hydration
- [x] Daily stats
- [x] Sleep
- [x] Weight
### Intermittent Fasting
- [x] [Zero](https://play.google.com/store/apps/details?id=com.zerofasting.zero): an app I used to track my period of fasting, since July 2022.

## Transportation data
- [x] Car
- [x] Train
- [x] Plane

## Listening history
- [x] [Podcast Addict](https://podcastaddict.com/): Podcast player that I use since 2017.
- [ ] [Spotify](spotify.com/): I have a subscription since 2017.

## Finance
- [x] [My Stock Portfolio](https://play.google.com/store/apps/details?id=co.peeksoft.stocks&hl=en&gl=US): to track my stock investments.


## Digital activity
- [ ] [ActivityWatch](https://activitywatch.net/): tracking my computer and phone usage, since June 2022.

## Vocabulary
- [x] [Anki](https://play.google.com/store/apps/details?id=com.ichi2.anki): a flashcard app that I have been using to learn Mandarin and English vocab for 832 days in a row (and counting!).

## Manual logging
- [ ] [Loop Habit Tracker](https://play.google.com/store/apps/details?id=org.isoron.uhabits): used to track various non automatable metrics such as coffee, alcohol, cold showers, feeling sick/headache/hot/cold.
- [ ] Personal Timeline: used to track various non automatable metrics such as place of residency, workplace, vacations etc.  

# Architecture
## From Phone
All the apps I want to collect data from have a backup function. Some of them can also perform backups on a schedule. I use [Autosync](https://play.google.com/store/apps/details?id=com.ttxapps.drivesync) to synchronize these backup files onto my Google Drive account. 

> Note: even though most Android apps write backup files on Google Drive, these files are hidden from the user and complex to access ([see here](https://stackoverflow.com/questions/22832104/how-can-i-see-hidden-app-data-in-google-drive)).

## Serving data (2026 revival)

The original design collected Garmin data with Google Cloud Functions
into CockroachDB, and read phone-app backups (Anki, Podcast Addict,
Zero, My Stock Portfolio) from Google Drive at page load. Collectors
stopped in January 2024.

Since December 2026 the Garmin archive is the source of truth: raw
files plus a full SQLite database, updated daily through the official
Garmin API, with a multi-source consolidated daily table (Withings,
Xiaomi, Garmin, Google Fit, provenance per value). A small serving
SQLite database (`qs-serving.sqlite.gz`, about 2 MB) is built from
those archives by `scripts/build_serving_db.py`, stored on Google
Drive, and downloaded by the Streamlit app at cold start. There is no
database server and no per-query cost; CockroachDB and the Cloud
Functions collectors are retired (code kept in `google_cloud_functions/`
for history).

The serving database holds aggregate tables for every source: Garmin
and Fit (daily, sleep, hourly HR/stress, activities), Anki (daily
reviews per deck, HSK progress), Podcast Addict (listened episodes),
My Stock Portfolio (dividends), Train and Plane trips, and the Fuelio
car fuel log. Each source carries its data-through date in a `sources`
table, shown on its page: Anki and Podcast Addict depend on phone
Autosync backups, so their dates reflect the last backup. Fasting
(Zero) is parked.

## Streamlit App
I use streamlit to build my [app](https://hugolmn-quantified-self-streamlit-app-75audf.streamlit.app/).

Why streamlit?
- No infrastructure to manage.
- App deployed from a Github repository within seconds after each commit.
- Focus on the logic.
- Free.
> Disclaimer: I have no ties with Streamlit, these arguments are solely based on my experience working with it.
## Diagrams
### Phone Data Flow
![Diagram for phone data](docs/diagram/phone_data_flow.png)
### Garmin Data Flow
![Diagram for Garmin data](docs/diagram/garmin_data_flow.png)
