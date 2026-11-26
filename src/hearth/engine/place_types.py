"""schema.org types that describe a business or a place someone can visit or call.

LocalBusiness and its subtypes, plus the civic places that publish hours and an address
(a park, a museum, a city hall). Organization alone is not one: a publisher or a
company is not a place, and its address on an article page is not the article's subject.
"""

_LOCAL_BUSINESS = """
LocalBusiness AnimalShelter ArchiveOrganization ChildCare Dentist DryCleaningOrLaundry
EmploymentAgency InternetCafe Library RadioStation RealEstateAgent RecyclingCenter SelfStorage
ShoppingCenter TelevisionStation TouristInformationCenter TravelAgency ProfessionalService
AutomotiveBusiness AutoBodyShop AutoDealer AutoPartsStore AutoRental AutoRepair AutoWash
GasStation MotorcycleDealer MotorcycleRepair
EmergencyService FireStation Hospital PoliceStation
EntertainmentBusiness AdultEntertainment AmusementPark ArtGallery Casino ComedyClub
MovieTheater NightClub
FinancialService AccountingService AutomatedTeller BankOrCreditUnion InsuranceAgency
FoodEstablishment Bakery BarOrPub Brewery CafeOrCoffeeShop Distillery FastFoodRestaurant
IceCreamShop Restaurant Winery
GovernmentOffice PostOffice
HealthAndBeautyBusiness BeautySalon DaySpa HairSalon HealthClub NailSalon TattooParlor
HomeAndConstructionBusiness Electrician GeneralContractor HVACBusiness HousePainter Locksmith
MovingCompany Plumber RoofingContractor
LegalService Attorney Notary
LodgingBusiness BedAndBreakfast Campground Hostel Hotel Motel Resort SkiResort VacationRental
MedicalBusiness CommunityHealth Dermatology DietNutrition Emergency Geriatric Gynecologic
MedicalClinic CovidTestingFacility Midwifery Nursing Obstetric Oncologic Optician Optometric
Otolaryngologic Pediatric Pharmacy Physician IndividualPhysician PhysiciansOffice
Physiotherapy PlasticSurgery Podiatric PrimaryCare Psychiatric PublicHealth
SportsActivityLocation BowlingAlley ExerciseGym GolfCourse PublicSwimmingPool SportsClub
StadiumOrArena TennisComplex
Store BikeStore BookStore ClothingStore ComputerStore ConvenienceStore DepartmentStore
ElectronicsStore Florist FurnitureStore GardenStore GroceryStore HardwareStore HobbyShop
HomeGoodsStore JewelryStore LiquorStore MensClothingStore MobilePhoneStore MovieRentalStore
MusicStore OfficeEquipmentStore OutletStore PawnShop PetStore ShoeStore SportingGoodsStore
TireShop ToyStore WholesaleStore
"""

_CIVIC_PLACES = """
CivicStructure Airport Aquarium Beach BoatTerminal BusStation Cemetery EventVenue
GovernmentBuilding CityHall Courthouse Embassy LegislativeBuilding Museum MusicVenue Park
ParkingFacility PerformingArtsTheater PlaceOfWorship BuddhistTemple Church CatholicChurch
HinduTemple Mosque Synagogue Playground PublicToilet RVPark SubwayStation TrainStation Zoo
TouristAttraction LandmarksOrHistoricalBuildings
"""

PLACE_TYPES = frozenset((_LOCAL_BUSINESS + _CIVIC_PLACES).split())
