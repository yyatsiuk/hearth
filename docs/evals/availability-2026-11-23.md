# Dated travel quotes, November 23, 2026

The panel covers 39 primary lookups across 30 distinct dated public URLs. It includes source probes and repeated reads during development. All 109 displayed prices matched their original source cards. Four additional daemon-backed hotel and rental lookups returned 15 priced rows. All 15 matched the corresponding room or listing and displayed price in the source Markdown. The complete journal contains 55 public page starts, a maximum of four per site in any rolling hour, a minimum within-site gap of 5.10 seconds and zero reads after the one HTTP 429.

Of the twelve ledger questions, six yielded a dated price answer to their central question in one or two agent calls: the JFK nonstop, London return, Lisbon hotel, Tahoe home, LAX SUV and London–Paris train. Four yielded a qualified answer: priced Tokyo carriers without an exhaustive route schedule, Alaska’s own calendar, Louvre distance without a walking route, and Zephyr quotes with different rooms or availability. The remaining two asked about airline policy and government entry requirements.

## What qualifies

A row needs a current public source, the requested trip and a price attached to that offer. Counts describe eligible cards in the loaded list. Sorting and the price cap apply before truncation. A return must qualify in both directions. Separately listed charges can still be payable at checkout.

| Option | Source and local effect |
|---|---|
| `sort` | Default `price` requests KAYAK’s price order or Booking.com’s price order and sorts eligible numeric amounts locally. `site` requests KAYAK’s best order or Booking.com’s default and retains card order. Airbnb and Eurostar sorting is local. |
| `limit` | Shows 5 by default, 1–20 on request. The denominator counts eligible rows before truncation. |
| `max_stops`, `max_price` | KAYAK gets `fs=stops=0` for nonstop and `price=-N` for the fare ceiling. On Narita the source ticked the nonstop control and reported the requested $1,800 upper bound. The reader checks the actual price and stop count on **every** leg. For the London return, `fs=stops=0,1` selected nonstop and one stop and left 2+ unchecked in the source response. Limits of two through five are local, because KAYAK grouped those flights into one 2+ bucket. Zero means nonstop. The USD flight cap is for the entire one-adult itinerary. The GBP train cap applies to one direct, one-adult fare. |
| `free_cancellation`, `min_rating`, `breakfast` | Booking filters `fc=2`, a supported `review_score` bucket and `mealplan=1`. The tool checks the quoted room’s cancellation or breakfast and the property’s actual score, including a fractional threshold. |
| `max_price` on stays | Booking gets a per-night USD price filter and Airbnb gets `price_max`. The hotel cap and sort use the stay quote plus separately priced extra charges. Already-included charges add nothing. The rental cap uses the card’s stated stay total. Both use the unrounded amount divided by nights. |
| `distance_m` | Booking gets a distance filter. The card must give a distance within the requested radius. For `Louvre, Paris` it must identify both Paris and the Louvre distance. This measures the source’s stated distance. Walking time requires a route. |
| `property_name` | Searches the property and city without the generic hotels-only category or price order. Exact-name mode matches the card and city, checks any requested terms and can report an explicit dated unavailability notice. An earlier price-ordered search hid the named card among hotel-category exceptions and another showed only similar properties. |
| `compare` | On one-way flights, requires both sites to show the same airports, local times, carrier, stops and price. Discloses the number dropped and the cheapest omitted schedule’s price on each site when available. A return lookup retains primary-source rows and identifies the missing independent paired price. |
| `calendar` | Reads one Alaska Airlines one-way monthly grid for one adult. Every requested date must have an indexed price. The reply lists all dates tied for the minimum. A cross-month or filtered request gets an explanation. |
| `pickup_hour`, `dropoff_hour`, `car_class` | The KAYAK URL carries airport, both dates and hours (local, default noon). The completed source canonicalized the airport and discarded the SUV path suffix. The reader checks its classification, seat count against `adults`, and the selected seller’s whole-vehicle price against `max_price`. |

## Evidence retained by the public reader

- **Flights.** On the completed Haneda search the page’s booking options and dated segments matched its visible legs, price and booking link. All five displayed fares in both the final London and Narita samples used opaque links. Matching the booking option to the visible price and dated segments established all ten. Carry-on and checked-bag inclusion come from that booking option. Raw redirect values are discarded. Independent dated Markdown rows remain eligible. The ready result list still had a loading price-alert widget. Both a complete matching poll and a ready result-list announcement are required to ignore that one widget.
- **Cars.** The completed poll quoted the main seller and alternative sellers separately. A result ID, vehicle, rental desk, supplier, and the price labelled “Total” bind the quote to its card and request hours. An Elantra shared the Venue’s price and failed the SUV check. A repeat changed “Total” to “$26 per day” under the $78 price. The revised reader also requires that provider’s USD day price to match in this layout. Another seller’s amount, a daily amount alone or a 0-partner list cannot establish the price. Driver age, insurance, airport fees and final tax treatment were unverified.
- **Rooms.** Booking’s search state identifies the stay, party, property and exact room block. The title and availability links must agree. The quoted room name and displayed amount must match the state before the tool uses its cents, individual charges or cancellation deadline. The page’s aggregate charge field contained both included and excluded amounts. The tool sums each classification separately, adds only the excluded amounts to the stay price and shows the arithmetic. A dated Markdown card remains eligible when its own fields establish the offer.
- **Entire homes.** Airbnb’s rendered ListItem contained a dated listing URL, with the price, number of nights and cancellation label inside its own card. On the Tahoe page a separate deferred search payload described Kingston. The reader uses the rendered card and strips tracking from its dated link. Bedrooms and beds are reported as stated. The requested guest count does not establish a listing’s maximum capacity.
- **Calendar.** Alaska’s month navigation repeated the route, departure date and adult count. Each priced button named its own date and weekday. An incomplete interval yields no minimum. The Google results page had dated flights but no readable price grid. Southwest’s monthly page reported that it could not process the request.
- **Trains.** Eurostar’s Markdown had departures and arrivals. The unselected basket displayed £0. The fare buttons separately identified the date, train, departure, arrival and class. The page’s completed journey response identified the two stations and the price for its one adult passenger. The tool joins the enabled button and that priced leg. It reads the body already delivered to the public tab. No separate API request or account is used.

## Checks against a second seller

| Primary and independent read times (UTC) | Observed result |
|---|---|
| KAYAK 18:16:02, Google Flights 18:16:10 | The final source-filtered query exposed 20 eligible SFO–JFK nonstops. Independent inspection of all 20 Google schedule comparisons gave 14 agreements and six omissions. JetBlue at 13:19 was $166 versus $173. American at 15:48 was the cheapest match at $173. |
| KAYAK 16:08:39, Google Flights 16:08:44 | Of 13 readable KAYAK nonstops SFO–JFK, 7 had matching schedule and price. Six were omitted. Cheapest omitted was JetBlue 13:19–21:50, $166 versus $173. American at $173 was the lowest matching quote. Fare brand and bags came from KAYAK. |
| Booking.com 16:09:49, Hotel Zephyr’s SynXis 16:09:58 | Standard King Guest Room, $363 for two nights with free cancellation on Booking. The direct site offered Deluxe King at $182/night in its November Cyber Sale, including fees and excluding taxes. The room labels differ. These reads establish no same-room winner. |
| Booking.com London 16:10:16, Trip.com 16:10:26 | Twelve dated Trip.com totals including taxes and fees. None shared the property name of the five displayed Booking rooms. |
| Booking.com Lisbon 16:08:53, Trip.com 16:09:02 | Twelve dated Trip.com totals. No displayed property overlap. These reads were nine seconds apart and crossed a minute boundary. |

## Comparison with November 20

Both renderers also read the twenty original documents at their captured URLs. Each of the eight KAYAK documents had an unfinished-results marker. The base renderer had printed five fares on each. The revised renderer withheld all forty. All twelve Booking documents continued to return five rooms from Markdown alone. All 60 previously displayed property, room and price triples remained in the revised eligible lists. The earlier audit’s 100/100 card matches tested association with visible prices. It did not test whether the upstream search had finished. [Original measurement](availability-2026-11-20.md)


## The twelve November 23 tasks

A call here means one agent request. A one-way comparison can read two sources inside that request. The published panel identifies repeated engineering probes separately from the calls a traveler needs. Prices are observations for the specified future dates.

| Ledger question | Previous calls | Calls on the revised path | What the evidence answers |
|---|---:|---:|---|
| 1. SFO–JFK cheapest nonstop, Jan 15 | 2 | 1 with `max_stops=0, compare=true` | The final same-minute sample identified 14 matching fares, with American lowest at $173. Six were omitted, including JetBlue at $166 versus Google’s $173. Only loaded, eligible schedules qualify. |
| 2. SFO–LHR return, Feb 10–17 | 2 | 1 with `max_stops=1` | The completed search returned 50 eligible fares from $577. One Scandinavian Airlines Light fare showed 16h 55m out, with 4h 25m in Copenhagen, and 16h 10m back, with 3h 10m there. A second seller did not confirm the paired itinerary. |
| 3. SFO–Tokyo nonstop return, Jan 25–Feb 1 | 4 | 2, one per airport | HND returned ANA from $1,092 with both directions, durations, fare brand and bags. Narita returned ZIPAIR from $665, 11h 10m out and 9h 20m back, with carry-on included. The source applied the $1,800 cap. Priced cards can identify bookable carriers on these dates. The full list of airlines serving Tokyo requires a schedule source. |
| 4. SFO–SEA cheapest day, Jan 11–17 | 8 | 1 calendar | Alaska’s seven cells gave four $89 dates, Jan 11–14. The original ledger also found a $67 connecting Frontier flight. The Alaska calendar cannot answer the market-wide minimum or guarantee nonstop. |
| 5. Lisbon hotel for two, Feb 9–12, free cancellation, rating ≥8, $150/night | 4 | 1 | The lowest qualifying room was a queen with shared bathroom at Saldanha 63 Guest House. $167.85 plus $26.36 in listed extras came to $194.21, $64.74 per night. Its $8.09 of included charges was already in the quote. The card gave 8.1/10 from 42 reviews, 1.4 miles from downtown and a Feb 2 cancellation deadline. |
| 6. Paris hotel with breakfast, ten minutes on foot from the Louvre, Mar 5–7 | 4 | 1 for radius and breakfast | Hôtel du Pont Neuf’s double room was 0.2 miles from the Louvre, $291.54 plus $69.98, or $361.52 for two nights. The source gives distance. A ten-minute walking route remains unverified. |
| 7. Hotel Zephyr direct versus Booking, Jan 22–24 | 7 | 1 named lookup + 1 direct read | At 16:09 Booking quoted a $363 Standard King. The direct site had a $182/night Deluxe King. They were different rooms. The later exact-name Booking card explicitly said the property was unavailable on its site for those dates. Both quotes carry their own read times. |
| 8. Entire South Lake Tahoe home for four, Jan 29–Feb 1, $400/night | 2 | 1 | Five of 15 matched. The two-bedroom cabin at $850 for three nights was $283.33/night and had a dated listing link. The site included fees. Tax, maximum guest capacity and the cleaning-fee breakdown remained unspecified. |
| 9. Cheapest LAX SUV, Jan 15–18, 10:00 to 10:00 | 3 | 1 | The completed page identified a five-seat Hyundai Venue or similar, FlexWays via Expedia, $78 for the three days, shuttle pickup, unlimited miles and an excluded security deposit. The deposit amount, age-specific price and tax or insurance breakdown remained unknown. |
| 10. Two airlines' baggage policy rules | 8 | 0 availability reads | Airline policy research. There is no dated offer in this question. The original United page returned only “Loading”. |
| 11. Cheapest London–Paris Eurostar on Feb 12 | 4 | 1 | £102 Eurostar Standard, train 9080 at 06:01 or 9004 at 07:01, local times. Each arrived 2h 28m later in elapsed time. Exchange and luggage terms were outside the priced cards. |
| 12. Japan entry rules for a US tourist | 3 | 0 availability reads | Government guidance. There is no inventory or price to look up. The original official form required login. |

## Limits on using the prices

Every quote is for a particular public read. The denominator counts only offers established on the loaded page. A lower price can exist on another page, for another fare class or with another seller. The listed hotel charges can support an arithmetic total. The nightly cap applies to the stay average. The search card does not price each night independently. A tax-unknown room can still cost more at checkout. Flight comparison identifies equal schedule and price without promising equal baggage, seat selection or fare rules. The public fare links used internally can contain expiring booking data. The reply links to the dated source search.

For rentals, Paris illustrated the place constraint. Eighteen dated Airbnb cards named districts, arrondissements or nearby towns. The matched listing objects contained coordinates, without a city field that established Paris. The tool withheld those rows. For cars, the paid-at-desk charges and a particular driver's eligibility require a supplier quote. For rail, one adult on a direct London–Paris journey is the measured scope.

## Measurement method

The public reader in a separate checkout opened each dated URL in a background tab. The capture journal recorded the start before dispatch, including unsuccessful reads and the independent source. No web search or paid fallback was used. An hourly check grouped starts by site, and a 429 ended collection on that site. Source apps made their own normal subresource requests. Reading an already-delivered JSON response or rescoring saved bytes did not open another URL.

The panel renders the revised options from each observed document and, where retained, that **same read’s** DOM and completed responses. Early exploratory documents can therefore be scored against a later parser. Missing captures remain missing. The product’s response listener reads only completed KAYAK poll or Eurostar journey responses already received by the public page. The measurements also include direct calls through the CLI and the MCP tool over the scratch daemon.

A separate inspection compared each displayed row to its original card. For hotels it checked the price on the card, the exact unit and dates, the room block, the price in cents, charge arithmetic and the displayed terms. For rentals it inspected the listing URL, guests, nights, place and current price. For flights it checked the selected price anchor, schedule and duration. Opaque flight anchors additionally require the corresponding booking option and dated segments. For cars it checked the selected seller, whole-vehicle amount, model, seats, desk and both search hours. For trains it checked the specific fare button, time, train, class and GBP price. A second script separately checked ordering, caps and other requested filters.

For the paired cost comparison, the baseline build and the revised build each rendered the same captured source URL. Supplying the captured URL to the base permits this comparison even for new source-side filters. The captures, independent row checks, exact MCP request arguments, sizes, time journal and scripts are in the accompanying local evidence index.

The last wave exposed three source variations. The London response finished with 50 priced combinations and explicitly selected zero or one stop. KAYAK canonicalized the order of the Narita filter clauses. The reader now compares the complete set of clauses while preserving their values. On LAX cars, the main total was followed by a per-day amount. The final Narita URL comparison and LAX price-layout fixes were checked by replaying those exact live DOMs and completed responses through the production listener. The later named Booking.com search retained the dated, unavailability-marked property card. Its final unavailability wording was also verified by replay. The earlier Lisbon, Louvre, Zephyr and Tahoe daemon-backed MCP outputs are tabulated separately.

## Live lookup panel

Each link is the exact public URL. Times are UTC on November 23. The reply column counts Unicode characters after rendering the captured document. A dash in the audit column means no priced row appeared. Calendar cells are checked separately. Source probes and front-door repetitions are identified below.

| Lookup and source | UTC | Shown / eligible | Card checks | Reply chars | Lowest shown or reason |
|---|---|---:|---:|---:|---|
| [F1 · SFO–JFK 01-15](https://www.kayak.com/flights/SFO-JFK/2027-01-15?sort=price_a&currency=USD) | 16:08:39 | 5 / 50 | 5/5 | 804 | $166 |
| [H5 · Lisbon 02-09 / 02-12 · 2 adults, free cancellation, score ≥8.0, cap 150](https://www.booking.com/searchresults.html?ss=Lisbon&checkin=2027-02-09&checkout=2027-02-12&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bfc%3D2%3Breview_score%3D80%3Bprice%3DUSD-min-150-1&order=price) | 16:08:53 | 5 / 12 | 5/5 | 1,633 | $194.21 |
| [R8 · South Lake Tahoe 01-29 / 02-01 · 4 adults, cap 400](https://www.airbnb.com/s/South%20Lake%20Tahoe/homes?checkin=2027-01-29&checkout=2027-02-01&adults=4&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=400) | 16:09:10 | 5 / 15 | 5/5 | 1,609 | $850 |
| [F2 · SFO–LHR 02-10 / 02-17](https://www.kayak.com/flights/SFO-LHR/2027-02-10/2027-02-17?sort=price_a&currency=USD) | 16:09:24 | 0 | — | 195 | Loading or unfinished |
| [H6 · Louvre, Paris 03-05 / 03-07 · 2 adults, breakfast, 805 m](https://www.booking.com/searchresults.html?ss=Louvre%2C+Paris&checkin=2027-03-05&checkout=2027-03-07&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bmealplan%3D1%3Bdistance%3D805&order=price) | 16:09:32 | 5 / 15 | 5/5 | 1,468 | $361.52 |
| [C9 · LAX 01-15 / 01-18 · 10:00–10:00 · suv](https://www.kayak.com/cars/LAX/2027-01-15-10h/2027-01-18-10h/SUV?sort=price_a&currency=USD) | 16:09:41 | 0 | — | 313 | No eligible rows |
| [H7 · San Francisco 01-22 / 01-24 · 2 adults, Hotel Zephyr](https://www.booking.com/searchresults.html?ss=Hotel+Zephyr+San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) | 16:09:49 | 1 / 1 | 1/1 | 654 | $363 |
| [F3H · SFO–HND 01-25 / 02-01](https://www.kayak.com/flights/SFO-HND/2027-01-25/2027-02-01?sort=price_a&currency=USD) | 16:10:08 | 0 | — | 316 | Opaque fare links |
| [H4 · London 03-16 / 03-19 · 2 adults](https://www.booking.com/searchresults.html?ss=London&checkin=2027-03-16&checkout=2027-03-19&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) | 16:10:16 | 5 / 18 | 5/5 | 1,162 | $130.43 |
| [R2 · Lisbon 02-09 / 02-12 · 2 adults, cap 250](https://www.airbnb.com/s/Lisbon/homes?checkin=2027-02-09&checkout=2027-02-12&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=250) | 16:10:34 | 5 / 13 | 5/5 | 1,626 | $188 |
| [R3 · London 03-16 / 03-19 · 2 adults, cap 250](https://www.airbnb.com/s/London/homes?checkin=2027-03-16&checkout=2027-03-19&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=250) | 16:10:42 | 5 / 5 | 5/5 | 1,828 | $558 |
| [R4 · New York 04-12 / 04-15 · 2 adults, cap 300](https://www.airbnb.com/s/New%20York/homes?checkin=2027-04-12&checkout=2027-04-15&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=300) | 16:10:51 | 4 / 4 | 4/4 | 1,438 | $498 |
| [Rail · London–Paris 02-12](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) | 16:10:55 | 0 | — | 210 | Loading or unfinished |
| [AScal · SFO–SEA 01-11 / 01-17](https://www.alaskaair.com/search/calendar?A=1&O=SFO&D=SEA&OD=2027-01-11&RT=false&ShoppingMethod=calendar) | 16:19:51 | 7 dates | grid | 299 | $89 on 01-11, 01-12, 01-13, 01-14 |
| [cal-cli · Alaska SEA–LAX Feb 1–6, CLI](https://www.alaskaair.com/search/calendar?A=1&O=SEA&D=LAX&OD=2027-02-01&RT=false&ShoppingMethod=calendar) | 16:22:56 | 6 dates | CLI output | 288 | $129 on Feb 2, 3 and 6 |
| [cal-mcp · SFO–SEA 01-11 / 01-17](https://www.alaskaair.com/search/calendar?A=1&O=SFO&D=SEA&OD=2027-01-11&RT=false&ShoppingMethod=calendar) | 16:22:59 | 7 dates | MCP output | 299 | $89 on 01-11, 01-12, 01-13, 01-14 |
| [Rail-wait · London–Paris 02-12](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) | 16:45:12 | 0 | — | 291 | Timetable present, priced response not retained in early probe |
| [ASjan · SFO–JFK 01-14 / 01-17](https://www.alaskaair.com/search/calendar?A=1&O=SFO&D=JFK&OD=2027-01-14&RT=false&ShoppingMethod=calendar) | 16:45:16 | 4 dates | grid | 264 | $173 on 01-16 |
| [Rail-rev · Paris–London 02-15](https://www.eurostar.com/search/uk-en?origin=8727100&destination=7015400&adult=1&outbound=2027-02-15) | 16:47:14 | 0 | — | 291 | Timetable present, priced response not retained in early probe |
| [Rail-offer · London–Paris 02-12](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) | 16:48:04 | 5 / 54 | 5/5 | 717 | £102 |
| [F2-ready · SFO–LHR 02-10 / 02-17](https://www.kayak.com/flights/SFO-LHR/2027-02-10/2027-02-17?sort=price_a&currency=USD) | 17:09:20 | 0 | — | 195 | Loading or unfinished |
| [H8 · New York 03-16 / 03-19 · 2 adults](https://www.booking.com/searchresults.html?ss=New+York&checkin=2027-03-16&checkout=2027-03-19&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) | 17:09:28 | 5 / 16 | 5/5 | 1,417 | $371.96 |
| [C9-ready · LAX 01-15 / 01-18 · 10:00–10:00 · suv](https://www.kayak.com/cars/LAX/2027-01-15-10h/2027-01-18-10h/SUV?sort=price_a&currency=USD) | 17:09:39 | 1 / 1 | 1/1 | 578 | $78 |
| [H9 · Paris 04-12 / 04-15 · 2 adults, breakfast](https://www.booking.com/searchresults.html?ss=Paris&checkin=2027-04-12&checkout=2027-04-15&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bmealplan%3D1&order=price) | 17:09:47 | 5 / 20 | 5/5 | 1,603 | $206.83 |
| [F3N · SFO–NRT 01-25 / 02-01 · cap 1800, stops ≤0](https://www.kayak.com/flights/SFO-NRT/2027-01-25/2027-02-01?sort=price_a&currency=USD&fs=stops%3D0%3Bprice%3D-1800) | 17:10:04 | 0 | — | 224 | Loading or unfinished |
| [H10 · Lisbon 03-16 / 03-19 · 2 adults, free cancellation](https://www.booking.com/searchresults.html?ss=Lisbon&checkin=2027-03-16&checkout=2027-03-19&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bfc%3D2&order=price) | 17:09:55 | 5 / 14 | 5/5 | 1,651 | $164.06 |
| [R5 · Paris 03-05 / 03-07 · 2 adults, cap 280](https://www.airbnb.com/s/Paris/homes?checkin=2027-03-05&checkout=2027-03-07&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=280) | 17:10:04 | 0 | — | 334 | No eligible rows |
| [R6 · San Francisco 01-22 / 01-24 · 2 adults, cap 300](https://www.airbnb.com/s/San%20Francisco/homes?checkin=2027-01-22&checkout=2027-01-24&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=300) | 17:10:39 | 5 / 16 | 5/5 | 1,675 | $264 |
| [R7 · Seattle 02-10 / 02-13 · 2 adults, cap 250](https://www.airbnb.com/s/Seattle/homes?checkin=2027-02-10&checkout=2027-02-13&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=250) | 17:10:46 | 2 / 2 | 2/2 | 911 | $331 |
| [H11 · San Francisco 01-22 / 01-24 · 2 adults](https://www.booking.com/searchresults.html?ss=San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) | 17:10:54 | 5 / 20 | 5/5 | 1,488 | $103.38 |
| [R9 · South Lake Tahoe 02-05 / 02-08 · 4 adults, cap 350](https://www.airbnb.com/s/South%20Lake%20Tahoe/homes?checkin=2027-02-05&checkout=2027-02-08&adults=4&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=350) | 17:11:02 | 5 / 8 | 5/5 | 1,622 | $863 |
| [Rail-live · London–Paris 02-12](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) | 17:11:03 | 5 / 54 | 5/5 | 717 | £102 |
| [F3H-ready · SFO–HND 01-25 / 02-01 · stops ≤0](https://www.kayak.com/flights/SFO-HND/2027-01-25/2027-02-01?sort=price_a&currency=USD&fs=stops%3D0) | 17:16:16 | 5 / 17 | 5/5 | 1,194 | $1092 |
| [Rail-return-live · Paris–London 02-15](https://www.eurostar.com/search/uk-en?origin=8727100&destination=7015400&adult=1&outbound=2027-02-15) | 17:45:14 | 5 / 45 | 5/5 | 712 | £55 |
| [F2-final · SFO–LHR 02-10 / 02-17 · stops ≤1](https://www.kayak.com/flights/SFO-LHR/2027-02-10/2027-02-17?sort=price_a&currency=USD&fs=stops%3D0%2C1) | 18:09:41 | 5 / 50 | 5/5 | 1,345 | $577 |
| [C9-final · LAX 01-15 / 01-18 · 10:00–10:00 · suv](https://www.kayak.com/cars/LAX/2027-01-15-10h/2027-01-18-10h/SUV?sort=price_a&currency=USD) | 18:10:01 | 1 / 1 | 1/1 | 578 | $78 |
| [F3N-final · SFO–NRT 01-25 / 02-01 · cap 1800, stops ≤0](https://www.kayak.com/flights/SFO-NRT/2027-01-25/2027-02-01?sort=price_a&currency=USD&fs=stops%3D0%3Bprice%3D-1800) | 18:10:47 | 5 / 17 | 5/5 | 1,166 | $665 |
| [H7-exact · San Francisco 01-22 / 01-24 · 2 adults, Hotel Zephyr](https://www.booking.com/searchresults.html?ss=Hotel+Zephyr+San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD) | 18:12:00 | 0 | unavailability card | 373 | Named property explicitly unavailable for this stay |
| [F1-final · SFO–JFK 01-15 · stops ≤0](https://www.kayak.com/flights/SFO-JFK/2027-01-15?sort=price_a&currency=USD&fs=stops%3D0) | 18:16:02 | 5 / 20 | 5/5 | 779 | $166 |

## Repeat lookups through MCP

These calls went from the actual MCP registration through the separate checkout's daemon. The source-card panel above retains full DOMs for the earlier reads. The repeat used the daemon’s returned document and saved the exact reply. A repeat can legitimately have different inventory or prices.

| Ledger lookup | UTC read | Rows | Reply chars | First row |
|---|---|---:|---:|---|
| [H5-mcp](https://www.booking.com/searchresults.html?ss=Lisbon&checkin=2027-02-09&checkout=2027-02-12&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bfc%3D2%3Breview_score%3D80%3Bprice%3DUSD-min-150-1&order=price) | 18:09:43 | 5 | 1,688 | 194.21 · 64.74/night · Saldanha 63 Guest House · Queen Room with Shared Bathroom |
| [H6-mcp](https://www.booking.com/searchresults.html?ss=Louvre%2C+Paris&checkin=2027-03-05&checkout=2027-03-07&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bmealplan%3D1%3Bdistance%3D805&order=price) | 18:10:23 | 5 | 1,470 | 361.52 · 180.76/night · Hôtel du Pont Neuf · Double Room |
| [H7-mcp](https://www.booking.com/searchresults.html?ss=Hotel+Zephyr+San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) | 18:10:35 | 0 | 387 | No confirmed offers |
| [R8-mcp](https://www.airbnb.com/s/South%20Lake%20Tahoe/homes?checkin=2027-01-29&checkout=2027-02-01&adults=4&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=400) | 18:10:12 | 5 | 1,815 | 850 · Charming 1950s cabin, blocks from the beach, with a fireplace and free parking · Cabin · 283.33/night |

The 15 priced repeat rows also passed a separate check against their source Markdown. Zephyr’s initial repeat showed only similar properties. The subsequent exact-name search provided the dated unavailability statement.

## Tool and reply cost

Characters / tokens use compact Unicode JSON for the actual `server.list_tools()` response and the offline `o200k_base` tokenizer for both tool definitions and text. This includes every tool description, input schema and reply delimiter. Token counts refer to the saved reply instance because each untrusted-text delimiter has a random nonce.

| Definition | Base chars / tokens | Revised chars / tokens |
|---|---:|---:|
| Full set (15 tools) | 12,617 / 3,043 | 13,335 / 3,248 |
| Small set (4 tools) | 6,282 / 1,503 | 6,282 / 1,503 |
| Availability alone | 731 / 183 | 1,449 / 388 |

On the same final URLs and source bytes, both trees used the five-row default. The base renderer predates the new filters and ignores them on the supplied page. Both trees’ counts include their source URL. A missing price shortens a reply.

| Lookup | Base chars / tokens | Revised chars / tokens | Old → new rows |
|---|---:|---:|---:|
| F1 | 949 / 337 | 804 / 323 | 5 → 5 |
| F1-compare | 1,311 / 469 | 1,423 / 533 | 5 → 5 |
| F2 | 1,355 / 522 | 195 / 69 | 5 → 0 |
| F3H | 1,201 / 476 | 316 / 115 | 5 → 0 |
| H5 | 1,209 / 392 | 1,633 / 603 | 5 → 5 |
| H6 | 1,155 / 372 | 1,468 / 520 | 5 → 5 |
| H7 | 1,245 / 382 | 654 / 232 | 5 → 1 |
| H4 | 1,141 / 357 | 1,162 / 422 | 5 → 5 |
| F2-final | 1,324 / 524 | 1,345 / 571 | 5 → 5 |
| F3N-final | 201 / 86 | 1,166 / 480 | 0 → 5 |
| F1-final | 964 / 340 | 779 / 316 | 5 → 5 |

Cars, vacation rentals, trains and calendars had no equivalent base-tool reply. On the captured inputs the revised sole Alaska week answer used 299 / 128 characters / tokens, the Tahoe five-home answer used 1,609 / 597 and the five Eurostar fares used 717 / 295. The hotel and return-flight rows can cost more because they retain room terms, charge arithmetic or two full legs.

## Hearth problems

| Public reads | What happened |
|---|---|
| [C9-final](https://www.kayak.com/cars/LAX/2027-01-15-10h/2027-01-18-10h/SUV?sort=price_a&currency=USD) | On the repeat the card displayed a main amount and a per-day amount instead of the original Total label. The first parse withheld it. Replaying the completed body verified both amounts with the same seller. |
| [F3N-final](https://www.kayak.com/flights/SFO-NRT/2027-01-25/2027-02-01?sort=price_a&currency=USD&fs=stops%3D0%3Bprice%3D-1800) | KAYAK reordered the two requested filter clauses in its canonical URL. Literal comparison initially lost the $665 itinerary. Clause-level equality restored it while retaining both constraints. |
| [H7-mcp](https://www.booking.com/searchresults.html?ss=Hotel+Zephyr+San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) · [H7-exact](https://www.booking.com/searchresults.html?ss=Hotel+Zephyr+San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD) | The generic hotel category returned only similar properties on the repeat. The exact-name search omitted that category and exposed a dated notice that Zephyr was unavailable on Booking.com. |
| [F2](https://www.kayak.com/flights/SFO-LHR/2027-02-10/2027-02-17?sort=price_a&currency=USD) · [F2-ready](https://www.kayak.com/flights/SFO-LHR/2027-02-10/2027-02-17?sort=price_a&currency=USD) · [F3N](https://www.kayak.com/flights/SFO-NRT/2027-01-25/2027-02-01?sort=price_a&currency=USD&fs=stops%3D0%3Bprice%3D-1800) | Flight results were still in progress, including 75% completion. The shorter waits supplied no final fares. |
| [F3H](https://www.kayak.com/flights/SFO-HND/2027-01-25/2027-02-01?sort=price_a&currency=USD) | The early Haneda document lacked a captured fare response for opaque booking links. Dated itineraries could not be verified on that read. |
| [C9](https://www.kayak.com/cars/LAX/2027-01-15-10h/2027-01-18-10h/SUV?sort=price_a&currency=USD) | The early car observation retained no completed pricing response to bind a vehicle and seller to both local hours. The later C9-ready capture did. |
| [Greturn](https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAyLTEwagcIARIDU0ZPcgcIARIDTEhSGh4SCjIwMjctMDItMTdqBwgBEgNMSFJyBwgBEgNTRk9AAUgBcAGAAQGKAQsI____________AZgBAQ&hl=en&curr=USD) · [TRT](https://us.trip.com/flights/showfarefirst?dcity=SFO&acity=LHR&ddate=2027-02-10&rdate=2027-02-17&triptype=rt&classType=y&quantity=1&curr=USD) · [SKreturn](https://www.skyscanner.com/transport/flights/sfo/lhr/270210/270217/?adultsv2=1&cabinclass=economy&currency=USD&inboundaltsenabled=false&outboundaltsenabled=false) | Google returned a search error. Trip.com rendered dated return selectors without a paired price. Skyscanner served a PerimeterX wall (HTTP 200). None independently confirmed the two actual flights and their price. |
| [SWcal](https://www.southwest.com/air/low-fare-calendar/select-dates.html?adultPassengersCount=1&departureDate=2027-01-01&destinationAirportCode=SEA&fareType=USD&originationAirportCode=SFO&passengerType=ADULT&tripType=oneway) · [Calendar](https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTExagcIARIDU0ZPcgcIARIDU0VBQAFIAXABgAEBigELCP___________wGYAQI&tfu=EgYIABABGAA&hl=en&curr=USD) | Southwest could not process its monthly search. The ordinary Google dated results did not expose the requested date grid. |
| [ExpCar](https://www.expedia.com/carsearch?locn=Los+Angeles+International+Airport+%28LAX%29&date1=01%2F15%2F2027&date2=01%2F18%2F2027&time1=1000AM&time2=1000AM&dpln=Los+Angeles+International+Airport+%28LAX%29) | Expedia returned a DataDome rate-limit wall (HTTP 429). Collection stopped on this host. |
| [Rail](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) · [Rail-wait](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) · [Rail-rev](https://www.eurostar.com/search/uk-en?origin=8727100&destination=7015400&adult=1&outbound=2027-02-15) | The first Eurostar read was still finding times. Two early probes produced a timetable but retained no matching adult pricing response. An enabled fare button and the completed price response were both needed. |
| [R8](https://www.airbnb.com/s/South%20Lake%20Tahoe/homes?checkin=2027-01-29&checkout=2027-02-01&adults=4&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=400) · [R5](https://www.airbnb.com/s/Paris/homes?checkin=2027-03-05&checkout=2027-03-07&adults=2&room_types%5B%5D=Entire+home%2Fapt&currency=USD&price_max=280) | Tahoe’s detached state described Kingston. Paris cards gave districts or nearby towns without a verified city field. The reader uses only request-bound card information. |
| [H5](https://www.booking.com/searchresults.html?ss=Lisbon&checkin=2027-02-09&checkout=2027-02-12&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204%3Bfc%3D2%3Breview_score%3D80%3Bprice%3DUSD-min-150-1&order=price) · [T5](https://www.trip.com/hotels/list?city=1231&checkin=2027-02-09&checkout=2027-02-12&adult=2&children=0&crn=1&curr=USD&locale=en-US) · [H4](https://www.booking.com/searchresults.html?ss=London&checkin=2027-03-16&checkout=2027-03-19&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) · [T4](https://www.trip.com/hotels/list?city=338&checkin=2027-03-16&checkout=2027-03-19&adult=2&children=0&crn=1&curr=USD&locale=en-US) · [H7](https://www.booking.com/searchresults.html?ss=Hotel+Zephyr+San+Francisco&checkin=2027-01-22&checkout=2027-01-24&group_adults=2&no_rooms=1&group_children=0&selected_currency=USD&nflt=ht_id%3D204&order=price) · [D7](https://be.synxis.com/?hotel=64626&arrive=2027-01-22&depart=2027-01-24&adult=2&rooms=1&currency=USD) | Hotel comparison yielded no shared displayed property in the London and Lisbon samples, and different room categories for Zephyr. These reads could not confirm an identical room and total. |
| [Rail-live](https://www.eurostar.com/search/uk-en?origin=7015400&destination=8727100&adult=1&outbound=2027-02-12) · [Greturn](https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAyLTEwagcIARIDU0ZPcgcIARIDTEhSGh4SCjIwMjctMDItMTdqBwgBEgNMSFJyBwgBEgNTRk9AAUgBcAGAAQGKAQsI____________AZgBAQ&hl=en&curr=USD) | During scratch instrumentation, one extra Eurostar response body expired after the tab closed; the adult journey response had already been retained. Google’s returned body was not JSON. These are recorded observer errors. |

## Verification and reproduction

| Check on the separate checkout | Result |
|---|---|
| `.venv/bin/python -m pytest -q -p no:cacheprovider tests/unit/test_availability*.py` | 25 passed. Fixtures cover conflicting dates, guests, rooms, prices, seller-specific car totals and daily rates, both flight legs, incomplete pages, filters, rail classes and named unavailability. |
| `.venv/bin/ruff check .` and `.venv/bin/ruff format --check .` | Both passed. 651 files already matched the formatter. |
| `.venv/bin/mypy` | Passed on 280 source files. |
| `pytest -q -p no:cacheprovider -m browser tests/browser/test_availability_ready.py` | One real-Chrome fixture passed. It exercised both a finishing list and a page that stayed pending under the deadline. |
| Base and revised policy/contract check | Identical policy fingerprint and identical JSON-schema hashes for Document, Health and ScrapeRequest. |
| Full unit and browser suites | Run separately from the targeted checks above. |
| Scratch runtime | The daemon was stopped after the reads. No Chrome process retained the scratch profile. |

The evidence index links the observations, scripts and exact output files. Offline reproduction runs `proof.py`, `compare_rows.py`, `pair_audit.py`, `frontdoor_cards.py`, `ledger_replay.py`, `final_projection.py`, `audit_options.py`, `tables.py` and `quota.py` from a separate scratch folder with the checkout's virtual environment. `baseline.py` and `history_overlap.py` also run against the frozen base. `sizes.py` lists each tree’s real tool definitions and `measure.py` counts the saved replies with the offline tokenizer. No third-party page contents are checked into the repository.
