"""
Contains classes to import LCI databases in Brightway project.
"""

from __future__ import annotations

import abc
import csv
import json
import os
import pkgutil
import re
from functools import partial
from io import StringIO
from pathlib import Path
from typing import Optional

import bw2data as bd
import bw2io as bi
import lca_algebraic as lcaa
import yaml
from apparun.parameters import ImpactModelParams
from bw2io.strategies import (
    assign_single_product_as_activity,
    create_composite_code,
    es2_assign_only_product_with_amount_as_reference_product,
    link_biosphere_by_flow_uuid,
    link_internal_technosphere_by_composite_code,
)
from pydantic_core import ValidationError

from appabuild.database.bw_databases import BwDatabase
from appabuild.database.serialized_data import SerializedActivity
from appabuild.database.user_database_elements import Activity, UserDatabaseContext
from appabuild.exceptions import SerializedDataError
from appabuild.logger import log_validation_error, logger

DATA_MODULE = "appabuild.data"


class Database:
    """
    Abstract class of a Database. Defines two mandatory methods for import.
    """

    def __init__(self, name: str):
        """
        Initializes a Database from its name and optionally its path.
        :param name: name of the database. Should be consistent with the name used in
        datasets.
        """
        self.name = name
        self.biosphere_name = None

    def execute_at_startup(self) -> None:
        """
        Method to be executed when running Appa Build to import the database. Default
        behavior is to reset all params, and to run import method only if its not
        already present in Brightway project.
        :return:
        """
        return

    @abc.abstractmethod
    def import_in_project(self) -> None:
        """
        Import the database in Brightway project.
        :return:
        """
        return


class ImpactProxiesDatabase(Database):
    """
    Impact proxies are datasets used to generate impacts without communicating with
    real biosphere flows and corresponding characterization factors. It can be used to
    easily import datasets from a database not compatible with Brightway by using
    another LCA software to do impact computation, or to use data from literature which
    are often given at the impact level, and not the LCI level.
    One proxy will be created for each LCIA method. Proxy's name is
    "{bw_method_name}_technosphere_proxy".
    """

    def __init__(
        self, biosphere_name: Optional[str] = None, replace: Optional[bool] = False
    ):
        Database.__init__(self, name="impact_proxies")
        self.existing_biosphere = True if biosphere_name is not None else False
        self.biosphere_name = (
            biosphere_name if biosphere_name is not None else self.name
        )
        self.replace = replace

    def execute_at_startup(self):
        super().execute_at_startup()
        if self.name not in bd.databases or self.replace:
            if self.name in bd.databases:
                del bd.databases[self.name]
            self.import_in_project()

    def import_in_project(self) -> None:
        """
        For each LCIA method, one dataset will be created with type biosphere, and
        another one with type technosphere which will have one unit of the corresponding
        biosphere proxy as input exchange. Both are necessary as characterization factor
        has to be connected with a biosphere dataset, and a technosphere dataset is
        necessary to be used by other technosphere datasets.
        A characterization factor of one is then added between each method and the
        corresponding proxy.
        :return:
        """
        logger.info("Loading impact proxies...")
        proxy_tech_database = bd.Database(self.name)
        tech_datasets = {}
        bio_datasets = {}
        ei_bio_database = bd.Database(self.biosphere_name)

        if not self.existing_biosphere:
            data = pkgutil.get_data(DATA_MODULE, "methods/ecoinvent_3.11_methods.csv")
            reader = csv.reader(StringIO(data.decode()), delimiter=";")
            for row in reader:
                method, category, indicator, unit = row
                key = self.name, method, category, indicator
                # todo add all empty methods
                # key = self.name = tuple csv
                if key not in bd.methods:
                    method = bd.Method(key)
                    method.register(
                        unit=unit,
                        filepath="methods/ecoinvent_3.11_methods.csv",
                        ecoinvent_version="3.11",
                        database=self.name,
                    )

        for method in bd.methods:
            method_name_without_db = (
                method if len(method) == 3 else method[1:]
            )  # first element of tuple is DB name except for EcoInvent 3.10 used for BAFU
            logger.info(f"Adding proxies for method {method_name_without_db}")
            bio_dataset = {
                "name": f"Impact proxy for {method_name_without_db}",
                "unit": "unit",
                "exchanges": [],
                "type": "emission",
            }
            if not self.existing_biosphere:
                bio_datasets[self.name, f"{method_name_without_db}_proxy"] = bio_dataset
            else:
                bio_dataset["code"] = f"{method_name_without_db}_proxy"
                bio_node = ei_bio_database.new_node(**bio_dataset)
                bio_node.save()
            tech_datasets[self.name, f"{method_name_without_db}_technosphere_proxy"] = {
                "name": f"Technosphere proxy for {method_name_without_db}",
                "unit": "unit",
                "location": "GLO",
                "production amount": 1,
                "exchanges": [
                    {
                        "type": "biosphere",
                        "amount": 1,
                        "input": [
                            self.biosphere_name,
                            f"{method_name_without_db}_proxy",
                        ],
                    }
                ],
            }
        if not self.existing_biosphere:
            proxy_tech_database.write({**bio_datasets, **tech_datasets})
        else:
            proxy_tech_database.write(tech_datasets)
        for method in bd.methods:
            method_name_without_db = method if len(method) == 3 else method[1:]
            if self.existing_biosphere:
                characterisation_factors = bd.Method(method).load()
            else:
                characterisation_factors = []
            biosphere_method_proxy_id = ei_bio_database.get(
                f"{method_name_without_db}_proxy"
            ).id
            if (
                len(
                    [
                        cf
                        for cf in characterisation_factors
                        if cf[0] == biosphere_method_proxy_id
                    ]
                )
                != 1
            ):
                characterisation_factors.append((biosphere_method_proxy_id, 1))
                bd.Method(method).write(characterisation_factors)
        logger.info("Impact proxies successfully loaded")


class EcoInventDatabase(Database):
    def __init__(
        self, version: str, system_model: str, replace: Optional[bool] = False
    ):
        self.version = version
        self.system_model = system_model
        self.replace = replace
        Database.__init__(self, f"ecoinvent-{self.version}-{self.system_model}")
        self.biosphere_name = f"ecoinvent-{self.version}-biosphere"

    def execute_at_startup(self):
        super().execute_at_startup()
        if self.name not in bd.databases or self.replace:
            if self.name in bd.databases:
                del bd.databases[self.name]
            if self.biosphere_name in bd.databases:
                del bd.databases[self.biosphere_name]
            if "impact_proxies" in bd.databases:
                del bd.databases["impact_proxies"]
            method_names = [method for method in bd.methods]
            for method in method_names:
                del bd.methods[method]
            self.import_in_project()
        else:
            logger.info(
                "EcoInvent and biosphere already imported in project. Use the replace "
                "flag if you want to import it again."
            )

    def import_in_project(self):
        logger.info(f"Downloading EcoInvent under the name {self.name}...")
        bi.import_ecoinvent_release(
            version=self.version,
            system_model=self.system_model,  # can be cutoff / apos / consequential / EN15804
            username=os.environ["BW_USER"],
            password=os.environ["BW_PASS"],
            biosphere_write_mode="replace",
            use_mp=False,
        )


class BafuDatabase(Database):
    """
    Bafu database. EcoSpold2 datasets have to be generated separately, following steps 1,
    2, 3 and 4 from https://github.com/Depart-de-Sentier/brightcon-2026-material/tree/main/hackathon/lca-lineage.
    """

    def __init__(
        self, name: str, ecospold2_datasets_path: str, replace: Optional[bool] = False
    ):
        """
        :param name: database name.
        :param ecospold2_datasets_path: path to the directory containing ecospold2 datasets (.spold format).
        Following the Brightcon 2026 hackathon tutorial, these datasets are located in
        ROOT_PATH/data/processed/ecospold2-biosphere310/datasets.
        """
        Database.__init__(self, name)
        self.replace = replace
        self.ecospold2_datasets_path = Path(ecospold2_datasets_path)
        self.biosphere_name = "ecoinvent-3.10-biosphere"

    def execute_at_startup(self):
        super().execute_at_startup()
        if self.name not in bd.databases or self.replace:
            if self.name in bd.databases:
                del bd.databases[self.name]
            if self.biosphere_name in bd.databases:
                del bd.databases[self.biosphere_name]
            if "impact_proxies" in bd.databases:
                del bd.databases["impact_proxies"]
            method_names = [method for method in bd.methods]
            for method in method_names:
                del bd.methods[method]
            self.import_in_project()
        else:
            logger.info(
                "Bafu and/or and biosphere already imported in project. Use the replace "
                "flag if you want to import it again."
            )

    def import_in_project(self):
        """
        This method follows the implementation proposed in https://github.com/Depart-de-Sentier/brightcon-2026-material/tree/main/hackathon/lca-lineage
        :return:
        """
        if not any(self.ecospold2_datasets_path.glob("*.spold")):
            raise FileNotFoundError(
                f"No exported EcoSpold 2 files found in {self.ecospold2_datasets_path}."
            )

        logger.info("Copying ecoinvent-3.10-biosphere.tar.gz project")
        bi.install_project(
            self.biosphere_name,
            project_name=bd.projects.current,
            projects_config={self.biosphere_name: "ecoinvent-3.10-biosphere.tar.gz"},
            overwrite_existing=True,
        )

        logger.info(f"{len(bd.Database(self.biosphere_name))} biosphere flows created")

        logger.info(f"Importing BAFU datasets from {self.ecospold2_datasets_path}...")
        importer = bi.SingleOutputEcospold2Importer(
            str(self.ecospold2_datasets_path),
            self.name,
            biosphere_database_name=self.biosphere_name,
            use_mp=False,
            add_product_information=False,
        )
        # Link the exported UUIDs while preserving the inventory and its uncertainty.
        importer.strategies = [
            es2_assign_only_product_with_amount_as_reference_product,
            assign_single_product_as_activity,
            create_composite_code,
            partial(link_biosphere_by_flow_uuid, biosphere=self.biosphere_name),
            link_internal_technosphere_by_composite_code,
        ]
        importer.apply_strategies()

        # The XML retains signed amounts; stats_arrays also needs this sign flag.
        for dataset in importer.data:
            for exchange in dataset["exchanges"]:
                if exchange.get("uncertainty type") == 2:  # Lognormal
                    exchange["negative"] = exchange["amount"] < 0

        importer.drop_unlinked(i_am_reckless=True)
        importer.write_database()


class ForegroundDatabase(Database):
    """
    Handles foreground data. Use datasets must have .json, .yaml or .yml extension to
    be imported. Dataset uuid is dataset file's name without extension.
    """

    def __init__(self, name, path):
        """
        Initializes a UserDatabase from its name, its path, its reference flow, and
        parameters if any.
        Reference flow has to be specified as import is done in a tree way with
        reference flow as a root.
        :param name: user database name
        :param path: user datasets root location

        """
        Database.__init__(self, name)
        self.path = path
        self.fu_name = ""
        self.parameters = None
        self.context = UserDatabaseContext(
            serialized_activities=[], activities=[], database=BwDatabase(name=name)
        )

    def set_functional_unit(self, fu_name: str, parameters: ImpactModelParams):
        self.fu_name = fu_name
        self.parameters = parameters

    def find_activities_on_disk(self) -> None:
        """
        Scans database's path to import every matching file as a SerializedActivity.
        Results are stored in object's context.
        :return:
        """
        logger.info("Loading foreground datasets...")
        for root, dirs, files in os.walk(self.path):
            for filename in [
                file for file in files if re.match(r".*\.(json|ya?ml)$", file)
            ]:
                logger.info("Loading dataset %s", filename)
                filepath = os.path.join(root, filename)
                if filename.endswith(".json"):
                    dataset_file = open(filepath, "r", encoding="utf8")
                    dataset = json.load(dataset_file)
                else:
                    with open(filepath, "r") as stream:
                        dataset = yaml.safe_load(stream)
                uuid = re.sub(r"\.(json|ya?ml)", "", filename)
                try:
                    serialized_activity = SerializedActivity(
                        **{**dataset, **{"database": self.name, "uuid": uuid}}
                    )

                    # Add warnings about empty fields and
                    # infos about fields with their default value
                    for key, value in serialized_activity.__dict__.items():
                        if type(value) in [list, dict, tuple] and len(value) == 0:
                            logger.warning("The field %s is empty", key)
                        elif key not in dataset:
                            logger.info(
                                "The field %s has its default value %s", key, value
                            )

                except ValidationError as e:
                    log_validation_error(e)
                    raise e
                self.context.serialized_activities.append(serialized_activity)
                logger.info("Dataset %s successfully loaded", filename)
        logger.info("Foreground datasets successfully loaded")

    def execute_at_startup(self):
        if self.name in bd.databases:
            lcaa.resetParams()
            del bd.databases[self.name]

        self.find_activities_on_disk()

    def execute_at_build_time(self):
        self.import_in_project()

    def import_in_project(self) -> None:
        """
        Import user database in Brightway project. Database is declared as foreground
        for lca_algebraic.
        This method will transform each used dataset from SerializedActivity and
        SerializedExchange to Activity and Exchange objects.
        Parameters are then propagated from the reference flow to the leaf activities.
        :return:
        """
        bw_database = bd.Database(self.name)
        serialized_fu = [
            serialized_activity
            for serialized_activity in self.context.serialized_activities
            if serialized_activity.name == self.fu_name
        ]
        if len(serialized_fu) > 1:
            raise SerializedDataError(
                f"Too many serialized activities matching for fu name {self.fu_name}."
            )
        if len(serialized_fu) < 1:
            raise SerializedDataError(
                f"No serialized activity matching for fu name {self.fu_name}."
            )
        serialized_fu = serialized_fu[0]
        fu = Activity.from_serialized_activity(serialized_fu, context=self.context)
        fu.propagate_parameters(context=self.context)
        fu.propagate_include_in_tree(context=self.context)
        to_write_activities = [
            activity.to_bw_format() for activity in self.context.activities
        ]
        bw_database.write(dict(to_write_activities))
        lcaa.setForeground(self.name)
